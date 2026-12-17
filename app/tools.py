"""Tool definitions (what the model sees) and the executor (what actually runs).

Every state change in the conversation happens here, as a side effect of a tool
call that passed its guards. The model proposes; this module disposes.
"""

import hashlib
from dataclasses import dataclass, field

from app import guards
from app.catalog import Catalog
from app.state import State
from app.store import Conversation, Order, Store

TOOL_DEFINITIONS = [
    {
        "name": "search_catalog",
        "description": (
            "Search the store catalog by keywords (English or Spanish). Returns up to 5 "
            "products with SKU, name, price and current stock. Always call this before "
            "quoting a product or price."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"query": {"type": "string", "description": "Keywords, e.g. 'wireless earbuds'."}},
            "required": ["query"],
        },
    },
    {
        "name": "create_order",
        "description": (
            "Create or update THE order for this conversation (there is at most one; calling "
            "again updates it, never duplicates it). Pass the full list of items each time. "
            "Include customer_name and delivery_address once the customer has given them. "
            "Items may be omitted when only adding details to an existing order."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "items": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "sku": {"type": "string"},
                            "quantity": {"type": "integer", "minimum": 1},
                        },
                        "required": ["sku", "quantity"],
                    },
                },
                "customer_name": {"type": "string"},
                "delivery_address": {"type": "string"},
            },
        },
    },
    {
        "name": "request_human",
        "description": (
            "Hand the conversation to a human teammate. Use when the customer asks for a "
            "person, is upset, wants something you cannot do (refunds, changes to a "
            "confirmed order, waiting for a restock), or when you are unsure."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"reason": {"type": "string"}},
            "required": ["reason"],
        },
    },
]


@dataclass
class ToolOutcome:
    name: str
    input: dict
    ok: bool
    result: dict = field(default_factory=dict)
    refusal_code: str | None = None


def order_id_for(conversation_id: str) -> str:
    # Deterministic per conversation: the same conversation can never mint two orders.
    return "ORD-" + hashlib.sha1(conversation_id.encode()).hexdigest()[:6].upper()


class ToolExecutor:
    def __init__(self, store: Store, catalog: Catalog):
        self.store = store
        self.catalog = catalog

    def run(self, conv: Conversation, name: str, tool_input: dict) -> ToolOutcome:
        handler = {
            "search_catalog": self._search_catalog,
            "create_order": self._create_order,
            "request_human": self._request_human,
        }.get(name)
        if handler is None:
            return self._refuse(name, tool_input, guards.Refusal("unknown_tool", f"No tool named {name}."))
        return handler(conv, tool_input)

    # -- helpers ---------------------------------------------------------
    def _refuse(self, name: str, tool_input: dict, refusal: guards.Refusal) -> ToolOutcome:
        return ToolOutcome(name, tool_input, ok=False,
                           result={"error": refusal.code, "message": refusal.message},
                           refusal_code=refusal.code)

    def _move(self, conv: Conversation, target: State, reason: str) -> None:
        self.store.set_state(conv.id, conv.state, target, reason)
        conv.state = target

    # -- tools -----------------------------------------------------------
    def _search_catalog(self, conv: Conversation, tool_input: dict) -> ToolOutcome:
        products = self.catalog.search(str(tool_input.get("query", "")))
        if products and conv.state == State.BROWSING:
            self._move(conv, State.QUOTING, "search_catalog returned products")
        return ToolOutcome("search_catalog", tool_input, ok=True,
                           result={"products": [p.to_dict() for p in products]})

    def _create_order(self, conv: Conversation, tool_input: dict) -> ToolOutcome:
        existing = conv.order
        items_in = tool_input.get("items")
        if items_in is None and existing is None:
            return self._refuse("create_order", tool_input,
                                guards.Refusal("empty_order", "No items given and no existing order."))

        if items_in is not None:
            if refusal := guards.check_items(self.catalog, items_in):
                return self._refuse("create_order", tool_input, refusal)
            items = []
            for line in items_in:
                p = self.catalog.get(line["sku"])
                items.append({"sku": p.sku, "name": p.name, "quantity": line["quantity"], "unit_price": p.price})
        else:
            items = existing.items

        name = tool_input.get("customer_name") or (existing.customer_name if existing else None)
        address = tool_input.get("delivery_address") or (existing.delivery_address if existing else None)
        order = Order(
            order_id=existing.order_id if existing else order_id_for(conv.id),
            items=items,
            total=round(sum(i["quantity"] * i["unit_price"] for i in items), 2),
            customer_name=name,
            delivery_address=address,
        )
        target = State.AWAITING_PAYMENT if order.has_details else State.COLLECTING_DETAILS
        if refusal := guards.check_transition(conv.state, target):
            return self._refuse("create_order", tool_input, refusal)

        self.store.upsert_order(conv.id, order)
        conv.order = order
        self._move(conv, target, "create_order")
        missing = [f for f, v in (("customer_name", name), ("delivery_address", address)) if not v]
        return ToolOutcome("create_order", tool_input, ok=True,
                           result={"order": order.to_dict(), "state": target.value, "missing": missing})

    def _request_human(self, conv: Conversation, tool_input: dict) -> ToolOutcome:
        reason = str(tool_input.get("reason", "unspecified"))
        if refusal := guards.check_transition(conv.state, State.ESCALATED):
            return self._refuse("request_human", tool_input, refusal)
        self.store.add_review(conv.id, "escalation", reason)
        self._move(conv, State.ESCALATED, f"request_human: {reason}")
        return ToolOutcome("request_human", tool_input, ok=True,
                           result={"status": "a teammate will take over this conversation"})
