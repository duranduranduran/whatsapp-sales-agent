# From inference to state

*How an agent that kept re-confirming orders taught me to stop letting the model guess where the conversation was.*

## Symptom

A WhatsApp sales agent I worked on started looping on confirmations. A customer would give their name and address, get a total, and on the next message be asked to confirm the order again. Sometimes it re-asked for the address. Sometimes it summarized an order the customer had already changed. It wasn't every conversation, but it was enough that the team noticed it in the chats before any metric did.

## Wrong first idea

My first instinct was to fix the prompt: more explicit instructions ("never ask for details the customer already gave"), an example of a finished checkout, a stronger sentence about not re-confirming. It helped in the conversations I tested by hand. It didn't fix the problem.

## Evidence

When I read the failing conversations side by side instead of one at a time, the pattern was clear: the model was re-deriving the order state from chat history on every turn. Long conversations, a product change halfway through, or a customer answering two questions in one message all made that inference fragile. The "state" lived nowhere except in the model's reading of the transcript, so every turn was a fresh chance to read it wrong. More prompt text couldn't fix that, because the prompt wasn't where the state was lost.

## Fix

I moved the state out of the model and into code:

- An explicit state machine per conversation (browsing → quoting → collecting details → awaiting payment → confirmed, with escalation from anywhere), persisted in the database.
- State only changes as a side effect of tool calls that pass deterministic checks. The model proposes, code decides.
- Every model call gets the current state and the stored order injected into the system prompt as the source of truth. The model is never asked "where are we?", it is told.

I didn't switch it on directly. I first ran the state machine in **shadow mode**: it computed the state on every turn and logged where it disagreed with what the agent actually did, without changing any reply. That surfaced a few transitions I had modeled wrong (customers legitimately going back from "awaiting payment" to change an address) before any customer saw them. Only after the disagreements were understood did the state machine start driving the prompt.

The repeated confirmations stopped, and the conversations got shorter.

## Tradeoff

The machine is rigid on purpose. Flows I didn't model (splitting an order, adding a second order in the same chat) now need an explicit transition or a handoff to a human, where before the model would improvise, sometimes well. I accepted that: improvising well some of the time is worse than a predictable "let me get a teammate" when the conversation involves someone's money.

In this repo: [`app/state.py`](../../app/state.py), [`app/prompt.py`](../../app/prompt.py), and the test that asserts the state is fresh on every call in [`tests/test_agent.py`](../../tests/test_agent.py).
