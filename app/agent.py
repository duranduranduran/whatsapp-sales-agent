"""The agent loop. Read this file first.

One customer message = one turn:

  1. Load the conversation (state + order) from SQLite.
  2. If a human owns it (ESCALATED), store the message and stay silent.
  3. Loop, at most MAX_STEPS model calls:
       a. Rebuild the system prompt with the CURRENT state and order.
       b. Call the model with the tools.
       c. If it asked for tools: run each through ToolExecutor (guards live
          there), send the results back as tool_result blocks, go to (a).
       d. Otherwise: pass the reply through the output guard, store it, done.
  4. If the loop runs out of steps, hand off to a human instead of guessing.

Chat history sent to the model is plain text only. Tool calls from earlier turns
are not replayed: their effects already live in the state block, which is the
point of having one.
"""

import json
import re
from dataclasses import dataclass, field

from app import guards
from app.catalog import Catalog
from app.llm import LLM
from app.prompt import build_system_prompt
from app.state import State
from app.store import Conversation, Store
from app.tools import TOOL_DEFINITIONS, ToolExecutor, ToolOutcome

MAX_STEPS = 6

HANDOFF_REPLY = {
    "en": "I'm connecting you with a teammate who can help with this. They'll reply here shortly.",
    "es": "Te comunico con alguien del equipo que puede ayudarte con esto. Te escribirá por aquí en breve.",
}

_SPANISH_HINTS = re.compile(
    r"\b(hola|quiero|tienen|gracias|precio|pago|pedido|cuanto|cuánto|por favor|sí|envío|dirección|necesito)\b",
    re.I,
)


def guess_language(text: str) -> str:
    return "es" if _SPANISH_HINTS.search(text) else "en"


@dataclass
class TurnResult:
    replies: list[str] = field(default_factory=list)
    tool_outcomes: list[ToolOutcome] = field(default_factory=list)
    guards_triggered: list[str] = field(default_factory=list)
    state: State = State.BROWSING
    usage: list[dict] = field(default_factory=list)


class Agent:
    def __init__(self, store: Store, catalog: Catalog, llm: LLM):
        self.store = store
        self.llm = llm
        self.tools = ToolExecutor(store, catalog)

    # -- inbound ---------------------------------------------------------
    def handle_text(self, conversation_id: str, text: str) -> TurnResult:
        return self._turn(conversation_id, text, language=guess_language(text))

    def handle_image(self, conversation_id: str, caption: str = "") -> TurnResult:
        # Every image goes to the staff review queue, with or without an order:
        # customers send transfer receipts before an order exists (deposits,
        # installments), so "no order -> no review" would silently drop real
        # payments. See docs/case-studies/03-photo-is-not-a-payment.md.
        self.store.add_review(conversation_id, "image", caption or "(no caption)")
        note = (
            "[The customer sent an image"
            + (f' with the caption: "{caption}"' if caption else "")
            + ". You cannot see it. It was queued for staff review; it may be a product "
            "photo or a payment receipt. Do not treat it as a confirmed payment.]"
        )
        return self._turn(conversation_id, note, language=guess_language(caption))

    # -- staff action ----------------------------------------------------
    def verify_payment(self, conversation_id: str) -> TurnResult:
        """Called by staff (HTTP endpoint or CLI), never by the model. The
        confirmation text is written by code, not generated."""
        conv = self.store.get_conversation(conversation_id)
        if refusal := guards.check_payment_verification(conv.state, conv.order):
            raise ValueError(refusal.message)
        conv.order.payment_verified = True
        self.store.upsert_order(conv.id, conv.order)
        self.store.set_state(conv.id, conv.state, State.CONFIRMED, "payment verified by staff")
        last_user = next((m["text"] for m in reversed(self.store.history(conv.id)) if m["role"] == "user"), "")
        if guess_language(last_user) == "es":
            reply = f"✅ Pago verificado. Tu pedido {conv.order.order_id} por ${conv.order.total:.2f} está confirmado."
        else:
            reply = f"✅ Payment verified. Your order {conv.order.order_id} for ${conv.order.total:.2f} is confirmed."
        self.store.add_message(conv.id, "assistant", reply)
        return TurnResult(replies=[reply], state=State.CONFIRMED)

    # -- the loop --------------------------------------------------------
    def _turn(self, conversation_id: str, user_text: str, language: str) -> TurnResult:
        conv = self.store.get_conversation(conversation_id)
        turn = conv.user_turns  # 0-based index of this user message
        self.store.add_message(conv.id, "user", user_text)
        result = TurnResult(state=conv.state)

        if conv.state == State.ESCALATED:
            return result  # a human owns the conversation; the bot stays silent

        messages = self._history_as_messages(conv.id)
        for _ in range(MAX_STEPS):
            response = self.llm.complete(
                system=build_system_prompt(conv),  # rebuilt every call: state may have changed
                messages=messages,
                tools=TOOL_DEFINITIONS,
                conversation_id=conv.id,
                turn=turn,
            )
            result.usage.append(response.usage)

            if response.refused:
                self._handoff(conv, result, "model declined to answer", language)
                break

            if response.text:
                self._reply(conv, result, response.text)

            if not response.tool_calls:
                break

            messages.append({"role": "assistant", "content": response.assistant_content})
            tool_results = []
            for call in response.tool_calls:
                outcome = self.tools.run(conv, call.name, call.input)
                result.tool_outcomes.append(outcome)
                tool_results.append({
                    "type": "tool_result",
                    "tool_use_id": call.id,
                    "content": json.dumps(outcome.result, ensure_ascii=False),
                    "is_error": not outcome.ok,
                })
            # All results for one assistant message go back in ONE user message.
            messages.append({"role": "user", "content": tool_results})
        else:
            # Ran out of steps without a final answer: don't loop, hand off.
            self._handoff(conv, result, "agent exceeded max steps", language)

        result.state = conv.state
        return result

    # -- helpers ---------------------------------------------------------
    def _reply(self, conv: Conversation, result: TurnResult, text: str) -> None:
        safe, guard = guards.check_reply(text, conv.order)
        if guard:
            result.guards_triggered.append(guard)
        self.store.add_message(conv.id, "assistant", safe)
        result.replies.append(safe)

    def _handoff(self, conv: Conversation, result: TurnResult, reason: str, language: str) -> None:
        if conv.state != State.ESCALATED:
            result.tool_outcomes.append(self.tools.run(conv, "request_human", {"reason": reason}))
        self._reply(conv, result, HANDOFF_REPLY[language])

    def _history_as_messages(self, conversation_id: str) -> list[dict]:
        """Plain-text history, merged so roles alternate and it starts with the user."""
        merged: list[dict] = []
        for m in self.store.history(conversation_id):
            if merged and merged[-1]["role"] == m["role"]:
                merged[-1]["content"] += "\n" + m["text"]
            else:
                merged.append({"role": m["role"], "content": m["text"]})
        while merged and merged[0]["role"] != "user":
            merged.pop(0)
        return merged
