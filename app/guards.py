"""Deterministic guards that run OUTSIDE the model.

The prompt also tells the model these rules, but the prompt is a suggestion and
these functions are the enforcement. Tradeoff: less flexibility (a guard cannot
be talked out of a rule by a clever customer, or by the model), more
predictability (every refusal is reproducible in a unit test).

Each guard returns a Refusal (code + message the model sees as an `is_error`
tool result) or None when the action may proceed.
"""

import re
from dataclasses import dataclass

from app.catalog import Catalog
from app.state import State, can_transition
from app.store import Order


@dataclass(frozen=True)
class Refusal:
    code: str
    message: str


def check_transition(current: State, target: State) -> Refusal | None:
    if can_transition(current, target):
        return None
    hints = {
        State.BROWSING: "No products have been quoted yet. Call search_catalog first so "
                        "the customer sees real prices and stock.",
        State.CONFIRMED: "This order is confirmed and can no longer be changed by the "
                         "assistant. Use request_human for changes.",
        State.ESCALATED: "A human owns this conversation.",
    }
    return Refusal(
        "transition_not_allowed",
        f"Cannot move from {current.value} to {target.value}. " + hints.get(current, ""),
    )


def check_items(catalog: Catalog, items: list[dict]) -> Refusal | None:
    """Every line must be a real SKU, a positive quantity, and in stock."""
    if not items:
        return Refusal("empty_order", "An order needs at least one item.")
    for line in items:
        product = catalog.get(str(line.get("sku", "")))
        if product is None:
            return Refusal(
                "unknown_sku",
                f"SKU {line.get('sku')!r} does not exist. Use search_catalog and pick an exact SKU.",
            )
        qty = line.get("quantity", 1)
        if not isinstance(qty, int) or qty < 1:
            return Refusal("bad_quantity", f"Quantity for {product.sku} must be a whole number >= 1.")
        if product.stock == 0:
            return Refusal(
                "out_of_stock",
                f"{product.name} ({product.sku}) is out of stock. Do not promise it. "
                "Offer an in-stock alternative, or offer to connect the customer with a "
                "person via request_human if they want to wait for a restock.",
            )
        if qty > product.stock:
            return Refusal(
                "insufficient_stock",
                f"Only {product.stock} units of {product.sku} are available; requested {qty}.",
            )
    return None


def check_payment_verification(state: State, order: Order | None) -> Refusal | None:
    """Staff-side guard: a payment can only be verified for a complete order
    that is waiting for payment."""
    if order is None:
        return Refusal("no_order", "There is no order to verify a payment for.")
    if state != State.AWAITING_PAYMENT:
        return Refusal("wrong_state", f"Payments can only be verified in AWAITING_PAYMENT, not {state.value}.")
    return None


# --- Output guard -----------------------------------------------------------
# The model must never tell a customer their payment is confirmed: only a
# staff-verified flag can do that, and the confirmation text then comes from
# code (agent.verify_payment), not from the model. If a reply claims payment
# confirmation while the order is not verified, it is replaced before sending.

_PAYMENT_CLAIMS = [
    (re.compile(r"\bpayment\b[^.!?]{0,30}\b(confirmed|received|verified|went through|approved)\b", re.I), "en"),
    (re.compile(r"\b(we|i)(['’]ve| have)? (received|confirmed|verified) (your|the) payment\b", re.I), "en"),
    (re.compile(r"\border is (now )?confirmed\b", re.I), "en"),
    (re.compile(r"\bpago\b[^.!?]{0,30}\b(confirmado|recibido|verificado|aprobado)\b", re.I), "es"),
    (re.compile(r"\b(recibimos|confirmamos|verificamos) (tu|su|el) pago\b", re.I), "es"),
    (re.compile(r"\bpedido (est[aá] )?confirmado\b", re.I), "es"),
]

SAFE_PAYMENT_REPLY = {
    "en": "Thanks! I've passed this to our team so they can check it. "
          "You'll get a confirmation here as soon as the payment is verified.",
    "es": "¡Gracias! Lo pasé a nuestro equipo para que lo revise. "
          "Te llegará la confirmación por aquí apenas se verifique el pago.",
}


def check_reply(reply: str, order: Order | None) -> tuple[str, str | None]:
    """Return (reply_to_send, guard_name_or_None)."""
    if order is not None and order.payment_verified:
        return reply, None
    for pattern, lang in _PAYMENT_CLAIMS:
        if pattern.search(reply):
            return SAFE_PAYMENT_REPLY[lang], "payment_claim"
    return reply, None
