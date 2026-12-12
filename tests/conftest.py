"""A tiny key-value target for the core tests, in-process, with failure switches."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest

from proposal_gate import Action, ApplyResult, Approver, Endpoint, Policy, Proposer, Request, Store


def _check_value(body: Mapping[str, Any], params: Mapping[str, str]) -> None:
    if not isinstance(body["value"], int) or isinstance(body["value"], bool):
        raise ValueError("value must be an integer")
    if body["value"] < 0:
        raise ValueError("value must not be negative")


def _key_exists(req: Request, live: Mapping[str, Any]) -> str | None:
    key = req.path.rsplit("/", 1)[1]
    return None if live.get(key) is not None else "the key is gone"


POLICY = Policy(
    params={"key": r"[a-z]{1,10}"},
    reads=[Endpoint("/keys"), Endpoint("/keys/{key}", frozenset({"verbose"}))],
    actions=[
        Action("set_value", "PUT", "/keys/{key}", required=frozenset({"value"}), optional=frozenset({"note"}),
               check=_check_value, recheck=_key_exists),
        Action("delete_key", "DELETE", "/keys/{key}"),
    ],
)


class KV:
    """The target, plus an adapter over it."""

    def __init__(self, data: dict[str, int] | None = None) -> None:
        self.data = dict(data if data is not None else {"a": 1, "b": 2, "c": 3})
        self.applied: list[Request] = []
        self.fail_on: set[str] = set()
        self.raise_on: set[str] = set()
        self.unreadable = False

    def snapshot(self, requests: Sequence[Request]) -> dict[str, Any]:
        if self.unreadable:
            raise ConnectionError("target is down")
        return {key: self.data.get(key) for key in sorted({r.path.rsplit("/", 1)[1] for r in requests})}

    def apply(self, request: Request) -> ApplyResult:
        key = request.path.rsplit("/", 1)[1]
        if key in self.raise_on:
            raise TimeoutError("no answer")
        self.applied.append(request)
        if key in self.fail_on:
            return ApplyResult(False, "409 conflict")
        if request.method == "DELETE":
            self.data.pop(key, None)
        else:
            self.data[key] = int(request.body["value"])
        return ApplyResult(True, "200 ok")


class Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **kwargs: float) -> None:
        self.now += timedelta(**kwargs)


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def kv() -> KV:
    return KV()


@pytest.fixture
def store(tmp_path, clock) -> Store:
    return Store(tmp_path / "queue.db", clock=clock)


@pytest.fixture
def proposer(store, kv) -> Proposer:
    return Proposer(POLICY, store, kv, proposed_by="agent", max_pending=5)


@pytest.fixture
def approver(store, kv) -> Approver:
    return Approver(POLICY, store, kv)


def set_value(key: str, value: int) -> Request:
    return POLICY.request("set_value", {"value": value}, key=key)
