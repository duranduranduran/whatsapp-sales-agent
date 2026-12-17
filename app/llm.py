"""LLM client behind a small interface, with two implementations:

- ScriptedLLM: replays hand-written tool calls and replies, keyed by
  (conversation id, user turn). Offline, deterministic, $0. The default for the
  CLI, the server, tests, evals and CI.
- AnthropicLLM: the real Messages API with tool calling. Only used when you
  opt in (LLM_MODE=live or `evals/run.py --live`).

The agent loop (agent.py) cannot tell them apart, so every guard and state
transition is exercised identically in both.
"""

import os
from dataclasses import dataclass, field
from typing import Any, Protocol

import anthropic


@dataclass
class ToolCall:
    id: str
    name: str
    input: dict


@dataclass
class LLMResponse:
    text: str
    tool_calls: list[ToolCall]
    # The assistant message content to append to `messages` before sending tool
    # results back. For the live client these are the SDK's own blocks, passed
    # back unchanged (thinking blocks included).
    assistant_content: list[Any]
    refused: bool = False
    usage: dict = field(default_factory=dict)


class LLM(Protocol):
    def complete(
        self, *, system: str, messages: list[dict], tools: list[dict], conversation_id: str, turn: int
    ) -> LLMResponse: ...


class ScriptExhausted(RuntimeError):
    pass


class ScriptedLLM:
    """Replays a script: {conversation_id: [turn_steps, ...]}.

    Each turn is a list of steps, consumed one per model call within that turn:
      {"say": "text"}                                  -> final reply, ends the turn
      {"tool": "name", "input": {...}}                 -> one tool call
      {"tools": [{"tool": ..., "input": ...}, ...]}    -> parallel tool calls
    A step may carry both "say" and tool(s), like a real model that talks before
    calling a tool.
    """

    def __init__(self, scripts: dict[str, list[list[dict]]] | None = None):
        self.scripts: dict[str, list[list[dict]]] = scripts or {}
        self._cursor: dict[tuple[str, int], int] = {}
        self.systems_seen: list[str] = []  # lets tests assert what the prompt contained

    def add_script(self, conversation_id: str, turns: list[list[dict]]) -> None:
        self.scripts[conversation_id] = turns

    def complete(self, *, system, messages, tools, conversation_id, turn) -> LLMResponse:
        self.systems_seen.append(system)
        turns = self.scripts.get(conversation_id)
        if turns is None or turn >= len(turns):
            raise ScriptExhausted(f"No script for conversation {conversation_id!r} turn {turn}")
        step_index = self._cursor.get((conversation_id, turn), 0)
        steps = turns[turn]
        if step_index >= len(steps):
            raise ScriptExhausted(f"Script for {conversation_id!r} turn {turn} ran out of steps")
        self._cursor[(conversation_id, turn)] = step_index + 1
        step = steps[step_index]

        calls_spec = step.get("tools") or ([{"tool": step["tool"], "input": step.get("input", {})}]
                                           if "tool" in step else [])
        calls = [
            ToolCall(id=f"toolu_{conversation_id}_{turn}_{step_index}_{i}", name=c["tool"], input=c.get("input", {}))
            for i, c in enumerate(calls_spec)
        ]
        text = step.get("say", "")
        content: list[dict] = [{"type": "text", "text": text}] if text else []
        content += [{"type": "tool_use", "id": c.id, "name": c.name, "input": c.input} for c in calls]
        return LLMResponse(text=text, tool_calls=calls, assistant_content=content)


class AnthropicLLM:
    """Live client. Plain Messages API, manual tool loop lives in agent.py."""

    def __init__(self, model: str | None = None):
        self.client = anthropic.Anthropic()
        self.model = model or os.environ.get("ANTHROPIC_MODEL", "claude-opus-5-5")

    def complete(self, *, system, messages, tools, conversation_id, turn) -> LLMResponse:
        response = self.client.beta.messages.create(
            model=self.model,
            max_tokens=16000,
            system=system,
            messages=messages,
            tools=tools,
            thinking={"type": "adaptive"},
            # Short sales chat: low effort keeps latency and cost down.
            output_config={"effort": "low"},
            # If a safety classifier declines, the API retries on a fallback model.
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
        )
        usage = {"input_tokens": response.usage.input_tokens, "output_tokens": response.usage.output_tokens}
        if response.stop_reason == "refusal":
            return LLMResponse(text="", tool_calls=[], assistant_content=[], refused=True, usage=usage)
        text = "".join(b.text for b in response.content if b.type == "text")
        calls = [ToolCall(id=b.id, name=b.name, input=b.input) for b in response.content if b.type == "tool_use"]
        return LLMResponse(text=text, tool_calls=calls, assistant_content=list(response.content), usage=usage)


def make_llm(mode: str | None = None) -> LLM:
    mode = (mode or os.environ.get("LLM_MODE", "scripted")).lower()
    if mode == "live":
        return AnthropicLLM()
    return ScriptedLLM()
