import sqlite3
from datetime import timedelta

import pytest

from proposal_gate import PendingCapReached, diff_state
from proposal_gate.model import EXECUTED, EXECUTING, EXPIRED, PENDING, REJECTED

from .conftest import set_value


def _add(store, **kw):
    return store.add_proposal(requests=[set_value("a", 9)], summary="s", proposed_by="agent",
                              observed={"a": 1}, ttl=kw.pop("ttl", timedelta(hours=1)), **kw)


def test_lifecycle_and_single_claim(store):
    pid = _add(store)
    assert store.get(pid).status == PENDING
    assert store.claim(pid, "x") is True
    assert store.claim(pid, "y") is False  # never twice
    assert store.reject(pid, "y") is False
    assert store.get(pid).status == EXECUTING
    assert store.record_result(pid, ok=True, results=[{"index": 0, "detail": "ok"}])
    assert store.get(pid).status == EXECUTED
    assert store.record_result(pid, ok=False, results=[]) is False  # only from executing


def test_reject(store):
    pid = _add(store)
    assert store.reject(pid, "p")
    assert store.get(pid).status == REJECTED
    assert store.claim(pid, "p") is False


def test_expiry(store, clock):
    pid = _add(store)
    clock.advance(hours=2)
    assert store.claim(pid, "p") is False  # the claim itself refuses an expired row
    assert store.expire_due() == [pid]
    assert store.get(pid).status == EXPIRED


def test_pending_cap(store):
    for _ in range(3):
        _add(store, max_pending=3)
    with pytest.raises(PendingCapReached):
        _add(store, max_pending=3)


def test_audit_log_is_append_only(store):
    store.log("event", "me", detail={"a": 1})
    conn = sqlite3.connect(store.path)
    with pytest.raises(sqlite3.DatabaseError, match="append-only"):
        conn.execute("UPDATE audit SET actor = 'someone else'")
    with pytest.raises(sqlite3.DatabaseError, match="append-only"):
        conn.execute("DELETE FROM audit")
    conn.close()
    assert store.audit()[0]["actor"] == "me"


def test_secret_is_stable_per_file(store, tmp_path):
    from proposal_gate import Store

    assert store.secret() == Store(store.path).secret()
    assert store.secret() != Store(tmp_path / "other.db").secret()


def test_diff_state():
    before = {"a": {"x": 1, "y": [1, 2]}, "b": 2, "gone": 1}
    after = {"a": {"x": 2, "y": [1, 2]}, "b": None, "new": {"k": 1}}
    got = {c.path: (c.kind, c.before, c.after) for c in diff_state(before, after)}
    assert got == {"a.x": ("changed", 1, 2), "b": ("changed", 2, None), "gone": ("removed", 1, None),
                   "new.k": ("added", None, 1)}
    assert diff_state({}, {}) == []
