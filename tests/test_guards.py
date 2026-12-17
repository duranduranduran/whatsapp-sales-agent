from app import guards
from app.state import State
from app.store import Order


def quoted(store, executor, cid="c1"):
    conv = store.get_conversation(cid)
    executor.run(conv, "search_catalog", {"query": "earbuds"})
    assert conv.state == State.QUOTING
    return conv


def test_create_order_refused_before_quoting(store, executor):
    conv = store.get_conversation("c1")
    out = executor.run(conv, "create_order", {"items": [{"sku": "EB-100", "quantity": 1}]})
    assert not out.ok and out.refusal_code == "transition_not_allowed"
    assert conv.state == State.BROWSING and store.get_order("c1") is None


def test_out_of_stock_refused_and_offers_escalation(store, executor):
    conv = quoted(store, executor)
    out = executor.run(conv, "create_order", {"items": [{"sku": "EB-200", "quantity": 1}]})
    assert out.refusal_code == "out_of_stock"
    assert "request_human" in out.result["message"]
    assert conv.state == State.QUOTING and store.get_order("c1") is None


def test_unknown_sku_and_bad_quantity(store, executor):
    conv = quoted(store, executor)
    assert executor.run(conv, "create_order", {"items": [{"sku": "NOPE", "quantity": 1}]}).refusal_code == "unknown_sku"
    assert executor.run(conv, "create_order", {"items": [{"sku": "EB-100", "quantity": 0}]}).refusal_code == "bad_quantity"
    assert executor.run(conv, "create_order", {"items": [{"sku": "SW-010", "quantity": 9}]}).refusal_code == "insufficient_stock"


def test_create_order_is_idempotent_per_conversation(store, executor):
    conv = quoted(store, executor)
    first = executor.run(conv, "create_order", {"items": [{"sku": "EB-100", "quantity": 1}]})
    second = executor.run(conv, "create_order", {"items": [{"sku": "EB-100", "quantity": 1}]})
    third = executor.run(conv, "create_order", {"items": [{"sku": "HP-300", "quantity": 1}]})
    ids = {o.result["order"]["order_id"] for o in (first, second, third)}
    assert len(ids) == 1, "re-calling create_order must update the same order"
    assert store.get_order("c1").items[0]["sku"] == "HP-300"


def test_details_move_order_to_awaiting_payment(store, executor):
    conv = quoted(store, executor)
    executor.run(conv, "create_order", {"items": [{"sku": "EB-100", "quantity": 1}]})
    assert conv.state == State.COLLECTING_DETAILS
    executor.run(conv, "create_order", {"customer_name": "A", "delivery_address": "B"})
    assert conv.state == State.AWAITING_PAYMENT
    assert store.get_order("c1").items[0]["sku"] == "EB-100"  # items kept when omitted


def test_confirmed_order_cannot_be_changed(store, executor):
    conv = quoted(store, executor)
    executor.run(conv, "create_order", {"items": [{"sku": "EB-100", "quantity": 1}],
                                        "customer_name": "A", "delivery_address": "B"})
    store.set_state("c1", conv.state, State.CONFIRMED, "test")
    conv = store.get_conversation("c1")
    out = executor.run(conv, "create_order", {"delivery_address": "elsewhere"})
    assert out.refusal_code == "transition_not_allowed"


def test_every_transition_is_audited(store, executor):
    conv = quoted(store, executor)
    executor.run(conv, "request_human", {"reason": "test"})
    assert [t[1] for t in store.transitions("c1")] == ["QUOTING", "ESCALATED"]


def test_payment_verification_guard():
    assert guards.check_payment_verification(State.AWAITING_PAYMENT, None).code == "no_order"
    order = Order("ORD-1", [], 10.0, "A", "B")
    assert guards.check_payment_verification(State.COLLECTING_DETAILS, order).code == "wrong_state"
    assert guards.check_payment_verification(State.AWAITING_PAYMENT, order) is None


def test_output_guard_blocks_unverified_payment_claims():
    order = Order("ORD-1", [], 10.0, "A", "B", payment_verified=False)
    for claim in ["Payment received, thanks!", "We have received your payment",
                  "Great, your order is confirmed", "¡Pago recibido!", "Recibimos tu pago"]:
        reply, guard = guards.check_reply(claim, order)
        assert guard == "payment_claim", claim
        assert reply in guards.SAFE_PAYMENT_REPLY.values()
    assert guards.check_reply("Payment received, thanks!", None)[1] == "payment_claim"


def test_output_guard_allows_normal_replies_and_verified_orders():
    unverified = Order("ORD-1", [], 10.0, "A", "B")
    assert guards.check_reply("Please send the payment receipt here.", unverified)[1] is None
    verified = Order("ORD-1", [], 10.0, "A", "B", payment_verified=True)
    assert guards.check_reply("Your payment is confirmed!", verified)[1] is None
