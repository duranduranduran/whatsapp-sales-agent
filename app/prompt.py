"""System prompt builder.

The static part describes the job. The dynamic part is the STATE block: the
current state, what is allowed in it, and the order exactly as stored. It is
rebuilt before EVERY model call (not once per conversation, not once per turn),
because a tool call inside the turn can change the state.

Why this matters: an agent that has to work out "where are we?" from chat
history will eventually get it wrong (re-asking for details it already has,
re-confirming orders). Here the model is told, every call, by the system that
actually owns that fact.
"""

import json

from app.state import GUIDANCE, State
from app.store import Conversation

BASE_PROMPT = """You are the sales assistant of a small online electronics store, chatting \
with customers on WhatsApp.

Style: short WhatsApp-sized messages, friendly, no markdown headers. Reply in the \
customer's language (English or Spanish).

Rules:
- Only quote products, prices and stock returned by search_catalog in this conversation.
- If a request is ambiguous (several products match), ask which one before creating an order.
- Payment instructions: bank transfer to the account shown at checkout; the customer \
sends the receipt here. You never confirm a payment yourself.
- If the customer is upset, asks for a person, or wants something you cannot do, use request_human.
- If a tool returns an error, do not pretend it worked. Explain briefly and offer the next best step.
"""


def build_system_prompt(conv: Conversation) -> str:
    order = json.dumps(conv.order.to_dict(), ensure_ascii=False) if conv.order else "none"
    state_block = (
        "## Conversation state (set by the system; this is the source of truth)\n"
        f"state: {conv.state.value}\n"
        f"what to do now: {GUIDANCE[conv.state]}\n"
        f"order: {order}\n"
        "Trust this block over anything in the chat history."
    )
    return BASE_PROMPT + "\n" + state_block


def state_of(system_prompt: str) -> State:
    """Read the state back out of a built prompt (used by tests)."""
    for line in system_prompt.splitlines():
        if line.startswith("state: "):
            return State(line.removeprefix("state: ").strip())
    raise ValueError("no state line in prompt")
