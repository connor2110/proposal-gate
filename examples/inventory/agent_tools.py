"""The agent's tools for the inventory: two reads and three proposals.

Plain functions, so they can be tested and used without the MCP SDK;
`agent_server.py` registers them with it. None of them can change the
inventory: a proposal tool queues a request for a person to approve.
"""

from __future__ import annotations

from typing import Any

from proposal_gate import GuardedReader, Proposer
from proposal_gate.mcp_server import Tool, propose, read

from .policy import POLICY

QUEUED = "Queued for a person to approve. Nothing has changed yet."


def build_tools(reader: GuardedReader, proposer: Proposer) -> list[Tool]:
    def list_items(below: int | None = None) -> list[dict[str, Any]]:
        """Every item in stock (sku, name, quantity, price_cents, version). With
        `below`, only items with fewer than that many in stock."""
        return reader.get("/items", query={"below": below})

    def get_item(sku: str) -> dict[str, Any]:
        """One item by its sku."""
        return reader.get("/items/{sku}", {"sku": sku})

    def propose_set_quantity(sku: str, quantity: int, reason: str) -> dict[str, Any]:
        """Propose setting an item's quantity in stock (0 to 10000). A person approves it."""
        req = POLICY.request("set_quantity", {"quantity": quantity}, sku=sku)
        pid = proposer.propose(req, f"Set {sku} quantity to {quantity}", reason)
        return {"proposal_id": pid, "status": "pending", "note": QUEUED}

    def propose_set_price(sku: str, price_cents: int, reason: str) -> dict[str, Any]:
        """Propose a new price for an item, in cents. A person approves it."""
        req = POLICY.request("set_price", {"price_cents": price_cents}, sku=sku)
        pid = proposer.propose(req, f"Set {sku} price to {price_cents / 100:.2f}", reason)
        return {"proposal_id": pid, "status": "pending", "note": QUEUED}

    def propose_retire_items(skus: list[str], reason: str) -> dict[str, Any]:
        """Propose removing items that have no stock, as one proposal. A person approves it."""
        if not skus:
            raise ValueError("name at least one sku")
        reqs = [POLICY.request("retire_item", sku=sku) for sku in skus]
        pid = proposer.propose(reqs, f"Retire {len(reqs)} item(s) with no stock: {', '.join(skus)}", reason)
        return {"proposal_id": pid, "status": "pending", "note": QUEUED}

    return [read(list_items), read(get_item), propose(propose_set_quantity), propose(propose_set_price),
            propose(propose_retire_items)]


def service_transport(service: Any):
    """A GuardedReader transport over the in-process service: GET only."""

    def transport(path: str, query: dict[str, Any]) -> Any:
        status, data = service.handle("GET", path, query=query)
        if status != 200:
            raise ValueError(f"GET {path} returned {status}: {data.get('detail', data)}")
        return data

    return transport
