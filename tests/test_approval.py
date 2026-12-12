import json
import sqlite3

import pytest

from proposal_gate import Approver, NotAllowed, Refused
from proposal_gate.approval import (
    BAD_TOKEN,
    CLAIMED_ELSEWHERE,
    EXPIRED,
    NOT_ALLOWED,
    NOT_FOUND,
    NOT_PENDING,
    STALE,
    STATE_UNREADABLE,
)
from proposal_gate.model import EXECUTED, FAILED, REJECTED

from .conftest import POLICY, set_value


def test_propose_sends_nothing_and_records_what_the_agent_saw(proposer, kv, store):
    pid = proposer.propose(set_value("a", 10), "set a to 10", "because")
    assert kv.applied == [] and kv.data["a"] == 1
    proposal = store.get(pid)
    assert proposal.observed == {"a": 1}
    assert store.audit()[0]["event"] == "proposed"


def test_propose_refuses_off_policy_requests(proposer, store):
    from proposal_gate import Request

    with pytest.raises(NotAllowed):
        proposer.propose(Request("set_value", "PUT", "/admin/reset", {"value": 1}), "sneaky")
    with pytest.raises(ValueError):
        proposer.propose([], "nothing")
    with pytest.raises(ValueError):
        proposer.propose(set_value("a", 1), "  ")
    assert store.list() == []


def test_clean_preview_then_confirm_applies_exactly_that(proposer, approver, kv, store):
    pid = proposer.propose([set_value("a", 10), set_value("b", 20)], "two")
    preview = approver.preview(pid)
    assert preview.confirmable and preview.keep == (0, 1) and preview.since_proposal == ()
    outcome = approver.confirm(pid, preview.token)
    assert outcome.ok
    assert kv.data == {"a": 10, "b": 20, "c": 3}
    assert [r.path for r in kv.applied] == ["/keys/a", "/keys/b"]
    assert store.get(pid).status == EXECUTED
    assert [r["sent"] for r in store.get(pid).results] == [True, True]


def test_change_since_proposal_blocks_by_default(proposer, approver, kv):
    pid = proposer.propose(set_value("a", 10), "a")
    kv.data["a"] = 5  # someone else moved it
    preview = approver.preview(pid)
    assert not preview.confirmable and preview.token is None
    assert [(c.path, c.before, c.after) for c in preview.since_proposal] == [("a", 1, 5)]
    assert "changed since" in preview.problems[0]


def test_change_since_proposal_can_be_allowed(proposer, store, kv):
    pid = proposer.propose(set_value("a", 10), "a")
    kv.data["a"] = 5
    approver = Approver(POLICY, store, kv, allow_changed=True)
    preview = approver.preview(pid)
    assert preview.confirmable and preview.since_proposal  # still shown
    assert approver.confirm(pid, preview.token).ok


def test_change_between_preview_and_confirm_sends_nothing(proposer, approver, kv, store):
    pid = proposer.propose(set_value("a", 10), "a")
    preview = approver.preview(pid)
    kv.data["a"] = 7
    with pytest.raises(Refused) as info:
        approver.confirm(pid, preview.token)
    assert info.value.code == STALE
    assert [(c.path, c.before, c.after) for c in info.value.changes] == [("a", 1, 7)]
    assert info.value.preview is not None and not info.value.preview.confirmable
    assert kv.applied == [] and kv.data["a"] == 7
    assert store.get(pid).status == "pending"
    assert store.audit()[0]["event"] == "confirm_refused"


def test_recheck_drop_blocks_unless_partial_allowed(proposer, store, kv):
    pid = proposer.propose([set_value("a", 10), set_value("b", 20)], "two")
    del kv.data["b"]
    strict = Approver(POLICY, store, kv)
    preview = strict.preview(pid)
    assert preview.dropped == ((1, "the key is gone"),) and not preview.confirmable
    partial = Approver(POLICY, store, kv, allow_partial=True, allow_changed=True)
    preview = partial.preview(pid)
    outcome = partial.confirm(pid, preview.token)
    assert outcome.ok and [r.path for r in kv.applied] == ["/keys/a"]
    assert outcome.results[1]["sent"] is False and "the key is gone" in outcome.results[1]["detail"]


def test_tokens_are_bound_to_a_previewed_proposal(proposer, approver, kv):
    p1 = proposer.propose(set_value("a", 10), "a")
    p2 = proposer.propose(set_value("b", 10), "b")
    t1 = approver.preview(p1).token
    for pid, token in [(p2, t1), (p1, "0" * 64), (p1, "")]:
        with pytest.raises(Refused) as info:
            approver.confirm(pid, token)
        assert info.value.code == BAD_TOKEN
    assert kv.applied == []


def test_a_token_works_once(proposer, approver, kv):
    pid = proposer.propose(set_value("a", 10), "a")
    token = approver.preview(pid).token
    approver.confirm(pid, token)
    with pytest.raises(Refused) as info:
        approver.confirm(pid, token)
    assert info.value.code == NOT_PENDING
    assert len(kv.applied) == 1


def test_a_racing_claim_loses(proposer, approver, store, kv, monkeypatch):
    pid = proposer.propose(set_value("a", 10), "a")
    token = approver.preview(pid).token
    real_claim = store.claim

    def someone_else_first(proposal_id, decided_by):
        real_claim(proposal_id, "someone else")  # lands between the checks and our claim
        return real_claim(proposal_id, decided_by)

    monkeypatch.setattr(store, "claim", someone_else_first)
    with pytest.raises(Refused) as info:
        approver.confirm(pid, token, "me")
    assert info.value.code == CLAIMED_ELSEWHERE
    assert kv.applied == []


def test_edited_queue_row_is_refused(proposer, approver, store, kv):
    pid = proposer.propose(set_value("a", 10), "a")
    conn = sqlite3.connect(store.path)
    tampered = [{"action": "set_value", "method": "PUT", "path": "/admin/reset", "body": {"value": 1}}]
    conn.execute("UPDATE proposals SET requests = ? WHERE id = ?", (json.dumps(tampered), pid))
    conn.commit()
    conn.close()
    with pytest.raises(Refused) as info:
        approver.preview(pid)
    assert info.value.code == NOT_ALLOWED
    assert kv.applied == []


def test_edit_after_preview_is_stale(proposer, approver, store, kv):
    pid = proposer.propose(set_value("a", 10), "a")
    token = approver.preview(pid).token
    conn = sqlite3.connect(store.path)
    edited = [{"action": "set_value", "method": "PUT", "path": "/keys/a", "body": {"value": 9999}}]
    conn.execute("UPDATE proposals SET requests = ? WHERE id = ?", (json.dumps(edited), pid))
    conn.commit()
    conn.close()
    with pytest.raises(Refused) as info:
        approver.confirm(pid, token)
    assert info.value.code == STALE and kv.applied == []


def test_unreadable_state_refuses_rather_than_guessing(proposer, approver, kv):
    pid = proposer.propose(set_value("a", 10), "a")
    token = approver.preview(pid).token
    kv.unreadable = True
    with pytest.raises(Refused) as info:
        approver.preview(pid)
    assert info.value.code == STATE_UNREADABLE
    with pytest.raises(Refused) as info:
        approver.confirm(pid, token)
    assert info.value.code == STATE_UNREADABLE and kv.applied == []


def test_expired_and_missing(proposer, approver, clock, store):
    pid = proposer.propose(set_value("a", 10), "a")
    token = approver.preview(pid).token
    clock.advance(hours=25)
    with pytest.raises(Refused) as info:
        approver.confirm(pid, token)
    assert info.value.code == EXPIRED
    assert store.get(pid).status == "expired"
    with pytest.raises(Refused) as info:
        approver.preview(999)
    assert info.value.code == NOT_FOUND


def test_stops_at_first_failure_and_records_every_request(proposer, approver, kv, store):
    pid = proposer.propose([set_value("a", 10), set_value("b", 20), set_value("c", 30)], "three")
    kv.fail_on.add("b")
    outcome = approver.confirm(pid, approver.preview(pid).token)
    assert not outcome.ok and "request 2 failed" in outcome.error
    assert [(r["sent"], r["ok"]) for r in outcome.results] == [(True, True), (True, False), (False, None)]
    assert "earlier request failed" in outcome.results[2]["detail"]
    assert store.get(pid).status == FAILED


def test_unknown_outcome_is_not_retried(proposer, approver, kv, store):
    pid = proposer.propose([set_value("a", 10), set_value("b", 20)], "two")
    kv.raise_on.add("a")
    outcome = approver.confirm(pid, approver.preview(pid).token)
    assert not outcome.ok and "outcome unknown" in outcome.results[0]["detail"]
    assert outcome.results[1]["sent"] is False
    assert store.get(pid).status == FAILED
    with pytest.raises(Refused):
        approver.confirm(pid, "x")


def test_reject_and_batch(proposer, approver, kv, store):
    p1 = proposer.propose(set_value("a", 10), "a")
    p2 = proposer.propose(set_value("b", 20), "b")
    p3 = proposer.propose(set_value("c", 30), "c")
    assert approver.reject(p3, "me", "no")
    assert store.get(p3).status == REJECTED
    assert not approver.reject(p3, "me")
    previews = approver.preview_all()
    assert [p.proposal.id for p in previews] == [p1, p2]
    kv.data["b"] = 0  # moves after the batch preview
    results = approver.confirm_many([(p.proposal.id, p.token) for p in previews])
    assert results[0].ok
    assert isinstance(results[1], Refused) and results[1].code == STALE
    assert kv.data == {"a": 10, "b": 0, "c": 3}
