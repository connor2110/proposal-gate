"""The write side of the inventory adapter. Only the approval process imports it."""

from __future__ import annotations

import json

from proposal_gate import ApplyResult, Request

from .policy import InventoryState


class InventoryAdapter(InventoryState):
    """Reads like InventoryState, and can apply one request."""

    def apply(self, request: Request) -> ApplyResult:
        status, data = self.service.handle(request.method, request.path, dict(request.body))
        return ApplyResult(ok=200 <= status < 300, detail=f"{status} {json.dumps(data, sort_keys=True)}")
