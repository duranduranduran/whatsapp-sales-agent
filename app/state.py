"""The conversation state machine.

This is the core idea of the project: the *code* owns where a conversation is
in the sales flow, not the model. Every turn, the current state and the order
are read from the database and written into the system prompt as the source of
truth (see prompt.py). The model never has to re-infer "did they already
confirm?" from chat history, and it cannot move the conversation to a state the
table below does not allow: transitions only happen as side effects of tools
that passed their guards (see guards.py / tools.py) or of staff actions.

    BROWSING -> QUOTING -> COLLECTING_DETAILS <-> AWAITING_PAYMENT -> CONFIRMED
                                    (any state) -> ESCALATED
"""

from enum import Enum


class State(str, Enum):
    BROWSING = "BROWSING"                    # no products shown yet
    QUOTING = "QUOTING"                      # catalog results with real prices shown
    COLLECTING_DETAILS = "COLLECTING_DETAILS"  # order exists, missing name/address
    AWAITING_PAYMENT = "AWAITING_PAYMENT"    # order complete, waiting for payment
    CONFIRMED = "CONFIRMED"                  # payment verified by staff, order final
    ESCALATED = "ESCALATED"                  # a human owns the conversation now


# Allowed transitions. Staying in the same state is always allowed and is not
# listed. Anything not in this table is refused, no matter what the model asks.
TRANSITIONS: dict[State, set[State]] = {
    State.BROWSING: {State.QUOTING, State.ESCALATED},
    State.QUOTING: {State.COLLECTING_DETAILS, State.AWAITING_PAYMENT, State.ESCALATED},
    State.COLLECTING_DETAILS: {State.AWAITING_PAYMENT, State.ESCALATED},
    # Back to COLLECTING_DETAILS covers "actually, ship it to another address".
    State.AWAITING_PAYMENT: {State.COLLECTING_DETAILS, State.CONFIRMED, State.ESCALATED},
    State.CONFIRMED: {State.ESCALATED},
    State.ESCALATED: set(),  # terminal for the bot: a human takes over
}


def can_transition(current: State, target: State) -> bool:
    return current == target or target in TRANSITIONS[current]


# What the model is told it may do in each state. Injected into the prompt.
GUIDANCE: dict[State, str] = {
    State.BROWSING: (
        "Help the customer find a product. Use search_catalog before quoting any "
        "product or price; never quote from memory."
    ),
    State.QUOTING: (
        "You have shown products. Answer questions, compare options, and when the "
        "customer picks a product and quantity, call create_order with the exact SKU."
    ),
    State.COLLECTING_DETAILS: (
        "An order exists but is missing the customer's name and/or delivery address. "
        "Ask only for what is missing, then call create_order again with the same items "
        "plus the details. If the customer changes the items, call create_order with "
        "the new items; it updates the same order."
    ),
    State.AWAITING_PAYMENT: (
        "The order is complete and waiting for payment. Share the total and the payment "
        "instructions. You can NOT confirm or acknowledge a payment: a staff member "
        "verifies payments and the system sends the confirmation. If the customer sends "
        "a receipt or image, say it was passed to the team for review."
    ),
    State.CONFIRMED: (
        "Payment was verified and the order is final. Answer delivery questions. "
        "Changes to a confirmed order need a human: use request_human."
    ),
    State.ESCALATED: "A human owns this conversation. Do not reply.",
}
