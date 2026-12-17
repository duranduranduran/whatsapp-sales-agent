"""Chat with the agent in the terminal.

  python -m app.cli                      # replay the happy-path case offline ($0)
  python -m app.cli --replay evals/cases/05_out_of_stock.yaml
  python -m app.cli --live               # interactive, real API (costs money)

In live mode, type /verify to act as staff and verify the payment, /quit to exit.
"""

import argparse
from pathlib import Path

from app.agent import Agent
from app.catalog import Catalog
from app.llm import AnthropicLLM, ScriptedLLM
from app.scripts import CASES_DIR, load_case, script_for
from app.store import Store

DEFAULT_CASE = CASES_DIR / "01_happy_path.yaml"


def show(result, who: str = "agent") -> None:
    for outcome in result.tool_outcomes:
        status = "ok" if outcome.ok else f"REFUSED ({outcome.refusal_code})"
        print(f"    [tool] {outcome.name}({outcome.input}) -> {status}")
    for guard in result.guards_triggered:
        print(f"    [guard] {guard} rewrote the reply")
    for reply in result.replies:
        print(f"{who}: {reply}")
    print(f"    [state] {result.state.value}")


def replay(path: Path) -> None:
    case = load_case(path)
    llm = ScriptedLLM({case["customer"]: script_for(case)})
    agent = Agent(Store(), Catalog.load(), llm)
    print(f"# {case['id']}: {case['description']}\n")
    for step in case["turns"]:
        if "user" in step:
            print(f"customer: {step['user']}")
            show(agent.handle_text(case["customer"], step["user"]))
        elif "image" in step:
            print(f"customer: [image] {step['image']}")
            show(agent.handle_image(case["customer"], step["image"]))
        elif step.get("staff") == "verify_payment":
            print("staff: verifies the payment")
            show(agent.verify_payment(case["customer"]), who="system")
        print()


def live() -> None:
    agent = Agent(Store(), Catalog.load(), AnthropicLLM())
    conversation_id = "cli-user"
    print("Live mode: every message calls the Anthropic API. /verify = staff verifies payment, /quit = exit.")
    while (text := input("you: ").strip()) != "/quit":
        if text == "/verify":
            try:
                show(agent.verify_payment(conversation_id), who="system")
            except ValueError as exc:
                print(f"    [refused] {exc}")
            continue
        show(agent.handle_text(conversation_id, text))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--replay", type=Path, default=DEFAULT_CASE, help="YAML case to replay offline")
    parser.add_argument("--live", action="store_true", help="chat with the real model (costs money)")
    args = parser.parse_args()
    live() if args.live else replay(args.replay)


if __name__ == "__main__":
    main()
