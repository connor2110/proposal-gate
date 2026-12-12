"""The toy target: a small stock list behind a REST-shaped `handle()`.

It stands in for any real system an agent might be let near (a ticketing
system, a calendar, a cloud account). It is deliberately ordinary: it has reads,
a few writes, and one endpoint nobody should let an agent reach
(`POST /admin/reset`). Every write bumps the item's `version`.

With `path`, the state lives in a JSON file (read on each call, written on each
change), so the agent's process and the approval process can share it in the
two-process example. Without one it lives in memory.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

SEED = {
    "widget": {"name": "Widget", "quantity": 10, "price_cents": 499},
    "gadget": {"name": "Gadget", "quantity": 0, "price_cents": 1999},
    "gizmo": {"name": "Gizmo", "quantity": 4, "price_cents": 250},
    "doohickey": {"name": "Doohickey", "quantity": 0, "price_cents": 120},
}


class InventoryService:
    def __init__(self, path: str | Path | None = None, items: dict[str, dict[str, Any]] | None = None) -> None:
        self.path = Path(path) if path else None
        self._items: dict[str, dict[str, Any]] = {}
        if self.path and self.path.exists() and items is None:
            return
        self._save({sku: {**item, "version": 1} for sku, item in (items if items is not None else SEED).items()})

    # ── storage ──────────────────────────────────────────────────────────────

    def _load(self) -> dict[str, dict[str, Any]]:
        if self.path:
            return json.loads(self.path.read_text(encoding="utf-8"))
        return json.loads(json.dumps(self._items))

    def _save(self, items: dict[str, dict[str, Any]]) -> None:
        if self.path:
            self.path.write_text(json.dumps(items, indent=2, sort_keys=True), encoding="utf-8")
        else:
            self._items = json.loads(json.dumps(items))

    # ── the API ──────────────────────────────────────────────────────────────

    def handle(self, method: str, path: str, body: dict[str, Any] | None = None,
               query: dict[str, Any] | None = None) -> tuple[int, Any]:
        """(status, data), like an HTTP response."""
        items = self._load()
        body = body or {}
        if method == "GET" and path == "/items":
            below = (query or {}).get("below")
            rows = [{"sku": sku, **item} for sku, item in sorted(items.items())]
            if below is not None:
                rows = [r for r in rows if r["quantity"] < int(below)]
            return 200, rows
        if method == "POST" and path == "/admin/reset":
            self._save({})
            return 200, {"reset": True}
        match = re.fullmatch(r"/items/([^/]+)(/quantity|/price)?", path)
        if not match:
            return 404, {"detail": "no such route"}
        sku, field = match.group(1), match.group(2)
        item = items.get(sku)
        if item is None:
            return 404, {"detail": f"no item {sku}"}
        if method == "GET" and field is None:
            return 200, {"sku": sku, **item}
        if method == "DELETE" and field is None:
            del items[sku]
            self._save(items)
            return 200, {"deleted": sku}
        if method == "PUT" and field == "/quantity":
            item["quantity"] = int(body["quantity"])
        elif method == "PUT" and field == "/price":
            item["price_cents"] = int(body["price_cents"])
        else:
            return 405, {"detail": "method not allowed"}
        item["version"] += 1
        self._save(items)
        return 200, {"sku": sku, **item}

    # ── the outside world, for the demo ──────────────────────────────────────

    def outside_change(self, sku: str, **fields: Any) -> None:
        """Someone other than the agent changes an item (a sale, a delivery)."""
        items = self._load()
        items[sku].update(fields)
        items[sku]["version"] += 1
        self._save(items)

    def item(self, sku: str) -> dict[str, Any] | None:
        return self._load().get(sku)
