"""The agent's side: validate requests and QUEUE them. Never send.

A `Proposer` holds the policy, the queue and a `StateReader`. It has no
Adapter, so nothing reachable from here can apply a request: the process a
model talks to should be built from a Proposer and read-only clients only.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import timedelta

from .adapter import StateReader
from .model import Request, canonical_json
from .policy import Policy
from .store import Store

MAX_REQUESTS = 50
_SUMMARY_MAX = 300
_REASON_MAX = 1000


class Proposer:
    def __init__(self, policy: Policy, store: Store, state: StateReader, *, proposed_by: str = "agent",
                 ttl: timedelta = timedelta(hours=24), max_pending: int | None = 20) -> None:
        self.policy = policy
        self.store = store
        self.state = state
        self.proposed_by = proposed_by
        self.ttl = ttl
        self.max_pending = max_pending

    def propose(self, requests: Request | Sequence[Request], summary: str, reason: str | None = None) -> int:
        """Check every request against the policy, record the state the agent is
        acting on, and queue the proposal. Returns its id; sends nothing.

        Raises ValueError (BodyRefused, PendingCapReached, bad input) or
        NotAllowed, each with a message meant for the agent."""
        reqs = [requests] if isinstance(requests, Request) else list(requests)
        if not reqs:
            raise ValueError("a proposal needs at least one request")
        if len(reqs) > MAX_REQUESTS:
            raise ValueError(f"a proposal may hold at most {MAX_REQUESTS} requests, not {len(reqs)}")
        summary = (summary or "").strip()
        if not summary:
            raise ValueError("a proposal needs a summary a person can read")
        if len(summary) > _SUMMARY_MAX or (reason and len(reason) > _REASON_MAX):
            raise ValueError(f"keep the summary under {_SUMMARY_MAX} and the reason under {_REASON_MAX} characters")
        for req in reqs:
            self.policy.check_request(req)
        observed = dict(self.state.snapshot(reqs))
        canonical_json(observed)  # refuse a snapshot that cannot be stored and compared
        pid = self.store.add_proposal(requests=reqs, summary=summary, reason=reason, proposed_by=self.proposed_by,
                                      observed=observed, ttl=self.ttl, max_pending=self.max_pending)
        self.store.log("proposed", self.proposed_by, proposal_id=pid,
                       detail={"summary": summary, "requests": [r.as_dict() for r in reqs]})
        return pid
