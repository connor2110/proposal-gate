"""What the agent may do to the inventory, declared once.

Reads: the stock list and one item. Actions it may PROPOSE: set an item's
quantity, set its price, retire an item that has no stock. Not reachable at
all: `POST /admin/reset`, or anything else the service grows later.

This module is read-only on purpose: the agent's process imports it, and
`InventoryState` can only read. The adapter that writes is in `adapter.py`,
which only the approval process imports.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from proposal_gate import Action, Endpoint, Policy, Request, StateUnavailable


def _int_in(value: Any, low: int, high: int, name: str) -> int:
    # bool is an int in Python; True is not a quantity.
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise ValueError(f"{name} must be a whole number from {low} to {high}")
    return value


def _check_quantity(body: Mapping[str, Any], params: Mapping[str, str]) -> None:
    _int_in(body["quantity"], 0, 10_000, "quantity")


def _check_price(body: Mapping[str, Any], params: Mapping[str, str]) -> None:
    _int_in(body["price_cents"], 1, 1_000_000, "price_cents")


def _key(sku: str) -> str:
    return f"item:{sku}"


def _sku(req: Request) -> str:
    return POLICY.params_of(req)["sku"]


def _exists(req: Request, live: Mapping[str, Any]) -> str | None:
    return None if live.get(_key(_sku(req))) else "the item no longer exists"


def _retirable(req: Request, live: Mapping[str, Any]) -> str | None:
    item = live.get(_key(_sku(req)))
    if not item:
        return "the item no longer exists"
    if item["quantity"] > 0:
        return f"it has {item['quantity']} in stock now; only an item with no stock is retired"
    return None


POLICY = Policy(
    params={"sku": r"[a-z0-9][a-z0-9-]{0,31}"},
    reads=[
        Endpoint("/items", frozenset({"below"})),
        Endpoint("/items/{sku}"),
    ],
    actions=[
        Action("set_quantity", "PUT", "/items/{sku}/quantity", required=frozenset({"quantity"}),
               check=_check_quantity, recheck=_exists, description="Set the quantity in stock."),
        Action("set_price", "PUT", "/items/{sku}/price", required=frozenset({"price_cents"}),
               check=_check_price, recheck=_exists, description="Set the price, in cents."),
        Action("retire_item", "DELETE", "/items/{sku}", recheck=_retirable,
               description="Remove an item that has no stock."),
    ],
)


class InventoryState:
    """The StateReader: the current record of every item the requests touch.
    A missing item is recorded as None (that is a fact, not a failure); a
    service error raises, so nothing is approved on a guess."""

    def __init__(self, service: Any) -> None:
        self.service = service

    def snapshot(self, requests: Sequence[Request]) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for sku in sorted({_sku(r) for r in requests}):
            status, data = self.service.handle("GET", f"/items/{sku}")
            if status == 404:
                out[_key(sku)] = None
            elif status == 200:
                out[_key(sku)] = {k: v for k, v in data.items() if k != "sku"}
            else:
                raise StateUnavailable(f"GET /items/{sku} returned {status}")
        return out
