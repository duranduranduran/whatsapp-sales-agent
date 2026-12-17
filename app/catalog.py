"""A tiny in-memory product catalog (invented generic electronics store).

Search is deliberately simple keyword scoring: the point of this repo is the
agent loop and its guards, not retrieval. See README "Next steps".
"""

import json
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path

CATALOG_PATH = Path(__file__).parent / "data" / "catalog.json"


@dataclass(frozen=True)
class Product:
    sku: str
    name: str
    price: float
    stock: int
    tags: tuple[str, ...]

    def to_dict(self) -> dict:
        return {"sku": self.sku, "name": self.name, "price": self.price, "stock": self.stock}


def _normalize(text: str) -> str:
    text = unicodedata.normalize("NFKD", text.lower())
    return "".join(c for c in text if not unicodedata.combining(c))


def _tokens(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", _normalize(text)))


class Catalog:
    def __init__(self, products: list[Product]):
        self._by_sku = {p.sku: p for p in products}

    @classmethod
    def load(cls, path: Path = CATALOG_PATH) -> "Catalog":
        raw = json.loads(path.read_text())
        return cls([Product(**{**p, "tags": tuple(p["tags"])}) for p in raw])

    def get(self, sku: str) -> Product | None:
        return self._by_sku.get(sku.strip().upper())

    def search(self, query: str, limit: int = 5) -> list[Product]:
        wanted = _tokens(query)
        scored = []
        for p in self._by_sku.values():
            haystack = _tokens(p.name + " " + " ".join(p.tags) + " " + p.sku)
            score = len(wanted & haystack)
            if score:
                scored.append((score, p.stock > 0, p))
        # Best match first; in-stock before out-of-stock on ties.
        scored.sort(key=lambda t: (-t[0], not t[1], t[2].sku))
        return [p for _, _, p in scored[:limit]]
