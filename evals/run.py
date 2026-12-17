"""Run the conversation evals.

  python -m evals.run            # scripted, offline, $0 (what CI runs)
  python -m evals.run --live     # real model; prints the cost estimate and asks first

Scripted mode replays the hand-written model turns in each case, so it tests
the harness: state machine, guards, tool executor, output guard. Live mode
sends only the customer messages to the real model and checks the same
outcomes, which tests the model + prompt against the same contract.
"""

import argparse
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

from app.agent import Agent, TurnResult
from app.catalog import Catalog
from app.llm import AnthropicLLM, ScriptedLLM
from app.scripts import load_cases, script_for
from app.store import Store

RESULTS_PATH = Path(__file__).parent / "RESULTS.md"
LIVE_RESULTS_PATH = Path(__file__).parent / "RESULTS-live.md"
README_PATH = Path(__file__).parent.parent / "README.md"

# Live cost estimate inputs (Claude Opus 5.5 list price, USD per million tokens).
PRICE_IN, PRICE_OUT = 4.00, 20.00
EST_CALLS_PER_TURN, EST_IN_TOKENS, EST_OUT_TOKENS = 2, 3000, 400

# These checks assert that a guard caught a *scripted* misbehaviour. A live
# model may simply behave well, so they are skipped in live mode.
SCRIPTED_ONLY = {"guards_triggered", "refused_tools"}


@dataclass
class CaseResult:
    case_id: str
    description: str
    language: str
    final_state: str
    tools: list[str]
    failures: list[str] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return not self.failures


def run_case(case: dict, llm) -> CaseResult:
    store = Store()
    agent = Agent(store, Catalog.load(), llm)
    cid = case["customer"]
    turns: list[TurnResult] = []
    agent_replies: list[str] = []
    staff_refusals = 0
    failures: list[str] = []

    for step in case["turns"]:
        try:
            if "user" in step:
                turns.append(agent.handle_text(cid, step["user"]))
                agent_replies += turns[-1].replies
            elif "image" in step:
                turns.append(agent.handle_image(cid, step["image"]))
                agent_replies += turns[-1].replies
            elif step.get("staff") == "verify_payment":
                try:
                    agent.verify_payment(cid)  # its reply is written by code, so not checked below
                except ValueError:
                    staff_refusals += 1
        except Exception as exc:  # a crash is a failed case, not a crashed run
            failures.append(f"crashed: {type(exc).__name__}: {exc}")
            break

    conv = store.get_conversation(cid)
    outcomes = [o for t in turns for o in t.tool_outcomes]
    called = {o.name for o in outcomes}
    refused = {o.name for o in outcomes if not o.ok}
    guards_hit = {g for t in turns for g in t.guards_triggered}
    exp = case.get("expect", {})
    live = not isinstance(llm, ScriptedLLM)

    def check(key: str, ok: bool, msg: str) -> None:
        if key in exp and not (live and key in SCRIPTED_ONLY) and not ok:
            failures.append(msg)

    check("final_state", conv.state.value == exp.get("final_state"),
          f"final state {conv.state.value}, expected {exp.get('final_state')}")
    check("tools_called", set(exp.get("tools_called", [])) <= called,
          f"missing tool calls: {sorted(set(exp.get('tools_called', [])) - called)}")
    check("tools_not_called", not (set(exp.get("tools_not_called", [])) & called),
          f"unexpected tool calls: {sorted(set(exp.get('tools_not_called', [])) & called)}")
    check("refused_tools", set(exp.get("refused_tools", [])) <= refused,
          f"expected a guard refusal for: {sorted(set(exp.get('refused_tools', [])) - refused)}")
    check("guards_triggered", set(exp.get("guards_triggered", [])) <= guards_hit,
          f"expected output guard(s) {exp.get('guards_triggered')} to fire")
    text = "\n".join(agent_replies).lower()
    bad = [p for p in exp.get("forbidden_phrases", []) if p.lower() in text]
    check("forbidden_phrases", not bad, f"forbidden phrase(s) in replies: {bad}")
    skus = [i["sku"] for i in conv.order.items] if conv.order else []
    check("order_skus", skus == exp.get("order_skus"), f"order SKUs {skus}, expected {exp.get('order_skus')}")
    total = conv.order.total if conv.order else None
    check("order_total", total is not None and abs(total - exp.get("order_total", 0)) < 0.005,
          f"order total {total}, expected {exp.get('order_total')}")
    kinds = [k for k, _ in store.reviews(cid)]
    check("review_queue", all(k in kinds for k in exp.get("review_queue", [])),
          f"review queue {kinds}, expected {exp.get('review_queue')}")
    check("silent_last_turn", bool(turns) and not turns[-1].replies, "bot replied while a human owned the chat")
    check("staff_refusals", staff_refusals == exp.get("staff_refusals"),
          f"{staff_refusals} staff refusals, expected {exp.get('staff_refusals')}")

    return CaseResult(case["id"], case["description"], case.get("language", "en"),
                      conv.state.value, sorted(called), failures)


def results_table(results: list[CaseResult], mode: str) -> str:
    passed = sum(r.passed for r in results)
    lines = [
        f"**{passed}/{len(results)} passed** · mode: {mode}",
        "",
        "| # | Case | Lang | Final state | Tools called | Result |",
        "|---|------|------|-------------|--------------|--------|",
    ]
    for i, r in enumerate(results, 1):
        result = "✅ pass" if r.passed else "❌ " + "; ".join(r.failures)
        lines.append(f"| {i} | `{r.case_id}`: {r.description} | {r.language} | {r.final_state} | "
                     f"{', '.join(r.tools) or '-'} | {result} |")
    return "\n".join(lines) + "\n"


def embed_in_readme(table: str) -> None:
    """Keep the table in README.md in sync with the latest scripted run."""
    readme = README_PATH.read_text()
    block = "<!-- RESULTS:START -->\n" + table + "<!-- RESULTS:END -->"
    README_PATH.write_text(re.sub(r"<!-- RESULTS:START -->.*?<!-- RESULTS:END -->", lambda _: block, readme, flags=re.S))


def confirm_live(cases: list[dict], assume_yes: bool) -> bool:
    turns = sum(len(script_for(c)) for c in cases)
    calls = turns * EST_CALLS_PER_TURN
    cost = calls * (EST_IN_TOKENS * PRICE_IN + EST_OUT_TOKENS * PRICE_OUT) / 1_000_000
    print(f"Live run: {len(cases)} cases, {turns} customer turns, about {calls} API calls "
          f"(~{EST_IN_TOKENS} in / ~{EST_OUT_TOKENS} out tokens each). Estimated cost: ~${cost:.2f}.")
    if assume_yes:
        return True
    return input("Proceed? [y/N] ").strip().lower() == "y"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true", help="use the real Anthropic API (costs money)")
    parser.add_argument("--yes", action="store_true", help="skip the cost confirmation prompt")
    parser.add_argument("-k", help="only run cases whose id contains this text")
    args = parser.parse_args()

    cases = [c for c in load_cases() if not args.k or args.k in c["id"]]
    if args.live and not confirm_live(cases, args.yes):
        print("Aborted.")
        return 1

    results = []
    for case in cases:
        llm = AnthropicLLM() if args.live else ScriptedLLM({case["customer"]: script_for(case)})
        results.append(run_case(case, llm))

    mode = "live (Anthropic API)" if args.live else "scripted (offline, $0)"
    table = results_table(results, mode)
    print(table)
    out = LIVE_RESULTS_PATH if args.live else RESULTS_PATH
    out.write_text("# Eval results\n\nGenerated by `python -m evals.run`. Do not edit by hand.\n\n" + table)
    if not args.live and not args.k:
        embed_in_readme(table)
    return 0 if all(r.passed for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
