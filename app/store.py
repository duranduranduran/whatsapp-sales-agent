"""SQLite persistence: conversations (with their state), messages, one order per
conversation, an audit log of state transitions, a staff review queue, and
processed inbound message IDs (WhatsApp retries webhooks; we must not answer twice).

Plain sqlite3 on purpose: a reviewer can read every query.
"""

import json
import sqlite3
import threading
from dataclasses import dataclass, field

from app.state import State

SCHEMA = """
CREATE TABLE IF NOT EXISTS conversations (
    id TEXT PRIMARY KEY,
    state TEXT NOT NULL,
    user_turns INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id TEXT NOT NULL,
    role TEXT NOT NULL,          -- 'user' | 'assistant'
    text TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS orders (
    conversation_id TEXT PRIMARY KEY,   -- at most one order per conversation
    order_id TEXT NOT NULL,
    items TEXT NOT NULL,                -- JSON list of {sku, name, quantity, unit_price}
    total REAL NOT NULL,
    customer_name TEXT,
    delivery_address TEXT,
    payment_verified INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS transitions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id TEXT NOT NULL,
    from_state TEXT NOT NULL,
    to_state TEXT NOT NULL,
    reason TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS review_queue (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id TEXT NOT NULL,
    kind TEXT NOT NULL,          -- 'image' | 'escalation'
    note TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS processed_inbound (
    message_id TEXT PRIMARY KEY
);
"""


@dataclass
class Order:
    order_id: str
    items: list[dict]
    total: float
    customer_name: str | None = None
    delivery_address: str | None = None
    payment_verified: bool = False

    @property
    def has_details(self) -> bool:
        return bool(self.customer_name and self.delivery_address)

    def to_dict(self) -> dict:
        return {
            "order_id": self.order_id,
            "items": self.items,
            "total": round(self.total, 2),
            "customer_name": self.customer_name,
            "delivery_address": self.delivery_address,
            "payment_verified": self.payment_verified,
        }


@dataclass
class Conversation:
    id: str
    state: State
    user_turns: int
    order: Order | None = field(default=None)


class Store:
    def __init__(self, path: str = ":memory:"):
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        self._db.executescript(SCHEMA)

    # -- conversations ---------------------------------------------------
    def get_conversation(self, conversation_id: str) -> Conversation:
        with self._lock, self._db:
            self._db.execute(
                "INSERT OR IGNORE INTO conversations (id, state) VALUES (?, ?)",
                (conversation_id, State.BROWSING.value),
            )
            row = self._db.execute(
                "SELECT * FROM conversations WHERE id = ?", (conversation_id,)
            ).fetchone()
        return Conversation(
            id=row["id"],
            state=State(row["state"]),
            user_turns=row["user_turns"],
            order=self.get_order(conversation_id),
        )

    def set_state(self, conversation_id: str, from_state: State, to_state: State, reason: str) -> None:
        """Write a state change plus its audit row. Callers must have checked
        can_transition() first; this method only persists."""
        if from_state == to_state:
            return
        with self._lock, self._db:
            self._db.execute(
                "UPDATE conversations SET state = ? WHERE id = ?", (to_state.value, conversation_id)
            )
            self._db.execute(
                "INSERT INTO transitions (conversation_id, from_state, to_state, reason) VALUES (?,?,?,?)",
                (conversation_id, from_state.value, to_state.value, reason),
            )

    def transitions(self, conversation_id: str) -> list[tuple[str, str, str]]:
        rows = self._db.execute(
            "SELECT from_state, to_state, reason FROM transitions WHERE conversation_id = ? ORDER BY id",
            (conversation_id,),
        ).fetchall()
        return [(r["from_state"], r["to_state"], r["reason"]) for r in rows]

    # -- messages --------------------------------------------------------
    def add_message(self, conversation_id: str, role: str, text: str) -> None:
        with self._lock, self._db:
            self._db.execute(
                "INSERT INTO messages (conversation_id, role, text) VALUES (?,?,?)",
                (conversation_id, role, text),
            )
            if role == "user":
                self._db.execute(
                    "UPDATE conversations SET user_turns = user_turns + 1 WHERE id = ?",
                    (conversation_id,),
                )

    def history(self, conversation_id: str, limit: int = 20) -> list[dict]:
        rows = self._db.execute(
            "SELECT role, text FROM messages WHERE conversation_id = ? ORDER BY id DESC LIMIT ?",
            (conversation_id, limit),
        ).fetchall()
        return [{"role": r["role"], "text": r["text"]} for r in reversed(rows)]

    # -- orders ----------------------------------------------------------
    def get_order(self, conversation_id: str) -> Order | None:
        row = self._db.execute(
            "SELECT * FROM orders WHERE conversation_id = ?", (conversation_id,)
        ).fetchone()
        if row is None:
            return None
        return Order(
            order_id=row["order_id"],
            items=json.loads(row["items"]),
            total=row["total"],
            customer_name=row["customer_name"],
            delivery_address=row["delivery_address"],
            payment_verified=bool(row["payment_verified"]),
        )

    def upsert_order(self, conversation_id: str, order: Order) -> None:
        with self._lock, self._db:
            self._db.execute(
                """INSERT INTO orders (conversation_id, order_id, items, total, customer_name,
                                       delivery_address, payment_verified)
                   VALUES (?,?,?,?,?,?,?)
                   ON CONFLICT(conversation_id) DO UPDATE SET
                     items = excluded.items, total = excluded.total,
                     customer_name = excluded.customer_name,
                     delivery_address = excluded.delivery_address,
                     payment_verified = excluded.payment_verified""",
                (
                    conversation_id, order.order_id, json.dumps(order.items), order.total,
                    order.customer_name, order.delivery_address, int(order.payment_verified),
                ),
            )

    # -- staff review queue ---------------------------------------------
    def add_review(self, conversation_id: str, kind: str, note: str) -> None:
        with self._lock, self._db:
            self._db.execute(
                "INSERT INTO review_queue (conversation_id, kind, note) VALUES (?,?,?)",
                (conversation_id, kind, note),
            )

    def reviews(self, conversation_id: str) -> list[tuple[str, str]]:
        rows = self._db.execute(
            "SELECT kind, note FROM review_queue WHERE conversation_id = ? ORDER BY id",
            (conversation_id,),
        ).fetchall()
        return [(r["kind"], r["note"]) for r in rows]

    # -- webhook idempotency ---------------------------------------------
    def mark_inbound_processed(self, message_id: str) -> bool:
        """Return True the first time a message id is seen, False on a retry."""
        with self._lock, self._db:
            cur = self._db.execute(
                "INSERT OR IGNORE INTO processed_inbound (message_id) VALUES (?)", (message_id,)
            )
            return cur.rowcount == 1
