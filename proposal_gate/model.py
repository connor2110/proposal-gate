"""The data a proposal is made of, and how two state snapshots are compared.

A *request* is one operation the target system would receive: an action name
(which `Action` in the project's `Policy` it is), a method, a concrete path and
a JSON body. A *proposal* is an ordered list of requests plus who asked, why,
a one-line summary for the human, and the state the proposer observed when it
asked (the `observed` snapshot). Nothing in this module talks to anything.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

PENDING = "pending"
EXECUTING = "executing"
EXECUTED = "executed"
FAILED = "failed"
REJECTED = "rejected"
EXPIRED = "expired"
STATUSES = (PENDING, EXECUTING, EXECUTED, FAILED, REJECTED, EXPIRED)


def canonical_json(value: Any) -> str:
    """JSON with sorted keys and no whitespace: equal values give equal text,
    so it can be hashed. Raises TypeError for anything not JSON-serialisable."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


@dataclass(frozen=True)
class Request:
    """One operation on the target. `body` is always a dict (empty for none)."""

    action: str
    method: str
    path: str
    body: Mapping[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {"action": self.action, "method": self.method, "path": self.path, "body": dict(self.body)}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Request:
        body = data.get("body")
        return cls(action=str(data["action"]), method=str(data["method"]), path=str(data["path"]),
                   body=dict(body) if isinstance(body, Mapping) else ({} if body is None else body))


@dataclass(frozen=True)
class Proposal:
    """A row of the queue, decoded."""

    id: int
    created_at: str
    expires_at: str
    proposed_by: str
    summary: str
    reason: str | None
    requests: tuple[Request, ...]
    observed: dict[str, Any]
    status: str
    decided_at: str | None = None
    decided_by: str | None = None
    executed_at: str | None = None
    results: tuple[dict[str, Any], ...] = ()
    error: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id, "created_at": self.created_at, "expires_at": self.expires_at,
            "proposed_by": self.proposed_by, "summary": self.summary, "reason": self.reason,
            "requests": [r.as_dict() for r in self.requests], "observed": self.observed,
            "status": self.status, "decided_at": self.decided_at, "decided_by": self.decided_by,
            "executed_at": self.executed_at, "results": list(self.results), "error": self.error,
        }


@dataclass(frozen=True)
class Change:
    """One difference between two snapshots, at a dotted path."""

    path: str
    kind: str  # "added", "removed" or "changed"
    before: Any = None
    after: Any = None

    def as_dict(self) -> dict[str, Any]:
        return {"path": self.path, "kind": self.kind, "before": self.before, "after": self.after}

    def __str__(self) -> str:
        if self.kind == "added":
            return f"{self.path}: added {self.after!r}"
        if self.kind == "removed":
            return f"{self.path}: removed (was {self.before!r})"
        return f"{self.path}: {self.before!r} -> {self.after!r}"


_MISSING = object()


def _flatten(value: Any, prefix: str, out: dict[str, Any]) -> None:
    if isinstance(value, Mapping) and value:
        for key in sorted(value, key=str):
            _flatten(value[key], f"{prefix}.{key}" if prefix else str(key), out)
    else:
        out[prefix] = value


def diff_state(before: Mapping[str, Any], after: Mapping[str, Any]) -> list[Change]:
    """Every leaf that differs between two snapshots, sorted by path.

    Nested mappings are walked; lists and scalars are compared whole. A key
    whose value became None is "changed", not "removed": None is a value
    (for example, "this item does not exist")."""
    flat_before: dict[str, Any] = {}
    flat_after: dict[str, Any] = {}
    for key, value in before.items():
        _flatten(value, str(key), flat_before)
    for key, value in after.items():
        _flatten(value, str(key), flat_after)
    changes = []
    for path in sorted(set(flat_before) | set(flat_after)):
        old = flat_before.get(path, _MISSING)
        new = flat_after.get(path, _MISSING)
        if old is _MISSING:
            changes.append(Change(path, "added", None, new))
        elif new is _MISSING:
            changes.append(Change(path, "removed", old, None))
        elif canonical_json(old) != canonical_json(new):
            changes.append(Change(path, "changed", old, new))
    return changes
