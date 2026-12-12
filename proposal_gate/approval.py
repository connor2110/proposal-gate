"""The approval protocol: preview against live state, then confirm that preview.

    preview(id)          the proposal exists, is pending and unexpired, and every
                         request still passes the policy (the stored row is never
                         trusted). The target's state is read NOW through the
                         adapter. Each request is rechecked against it (an action
                         may drop a request that no longer makes sense), and the
                         state is diffed against what the agent observed when it
                         proposed. If nothing blocks it, the preview carries a
                         token: an HMAC over the proposal, the requests that would
                         be sent and the live state they would be sent against.

    confirm(id, token)   repeats the preview from scratch. If the token is not
                         one this queue issued for this proposal, or the fresh
                         preview's token differs (the state moved, a request
                         would now be dropped, the row was edited), NOTHING is
                         sent and the refusal carries the fresh preview plus
                         what changed since the one the person saw. Otherwise
                         the proposal is claimed (once, atomically) and the
                         kept requests are applied in order, each at most once,
                         each checked against the policy again first, stopping
                         at the first failure.

    reject(id)           pending -> rejected.

By default a preview is not confirmable when anything the agent observed has
changed (`allow_changed=False`) or when a recheck would drop any request
(`allow_partial=False`): the person reasoned about the whole proposal against
the state it was made in, so a different state or a subset is a new decision,
and the agent should re-propose. Both can be relaxed per project.

The token binds the confirm to what was shown; it does not authenticate the
person. Who may call confirm is the deployment's job (see the README).
"""

from __future__ import annotations

import hashlib
import hmac
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from .adapter import Adapter
from .model import PENDING, Change, Proposal, canonical_json, diff_state
from .policy import BodyRefused, NotAllowed, Policy
from .store import Store

# Refusal codes. A front end maps each to its own wording.
NOT_FOUND = "not_found"
NOT_PENDING = "not_pending"
EXPIRED = "expired"
NOT_ALLOWED = "not_allowed"
STATE_UNREADABLE = "state_unreadable"
NOT_CONFIRMABLE = "not_confirmable"
BAD_TOKEN = "bad_token"  # noqa: S105 - a refusal code, not a secret
STALE = "stale"
CLAIMED_ELSEWHERE = "claimed_elsewhere"


class Refused(Exception):
    """The step cannot go on, and nothing was sent."""

    def __init__(self, code: str, proposal_id: int, detail: str = "", *, preview: Preview | None = None,
                 changes: Iterable[Change] = ()) -> None:
        self.code = code
        self.proposal_id = proposal_id
        self.detail = detail
        self.preview = preview
        self.changes = tuple(changes)
        super().__init__(f"proposal {proposal_id}: {code}" + (f" ({detail})" if detail else ""))

    def as_dict(self) -> dict[str, Any]:
        return {"code": self.code, "proposal_id": self.proposal_id, "detail": self.detail,
                "preview": self.preview.as_dict() if self.preview else None,
                "changes": [c.as_dict() for c in self.changes]}


@dataclass(frozen=True)
class Preview:
    """Exactly what confirming would do, against the state read just now."""

    proposal: Proposal
    live: dict[str, Any]
    keep: tuple[int, ...]  # 0-based indexes of the requests that would be sent
    dropped: tuple[tuple[int, str], ...]  # (index, reason) for each that would not
    since_proposal: tuple[Change, ...]  # observed-at-proposal -> live
    problems: tuple[str, ...] = ()
    token: str | None = field(default=None, repr=False)

    @property
    def confirmable(self) -> bool:
        return self.token is not None

    def as_dict(self) -> dict[str, Any]:
        dropped = dict(self.dropped)
        return {
            "proposal": self.proposal.as_dict(),
            "live": self.live,
            "requests": [{**r.as_dict(), "index": i, "send": i in self.keep, "dropped_because": dropped.get(i)}
                         for i, r in enumerate(self.proposal.requests)],
            "since_proposal": [c.as_dict() for c in self.since_proposal],
            "problems": list(self.problems),
            "confirmable": self.confirmable,
            "token": self.token,
        }


@dataclass(frozen=True)
class Outcome:
    """What confirm did. `results` has a row for EVERY request, sent or not."""

    proposal_id: int
    ok: bool
    results: tuple[dict[str, Any], ...]
    error: str | None

    def as_dict(self) -> dict[str, Any]:
        return {"proposal_id": self.proposal_id, "ok": self.ok, "results": list(self.results), "error": self.error}


class Approver:
    """The approval side. The only object in the package that holds an Adapter."""

    def __init__(self, policy: Policy, store: Store, adapter: Adapter, *, allow_changed: bool = False,
                 allow_partial: bool = False) -> None:
        self.policy = policy
        self.store = store
        self.adapter = adapter
        self.allow_changed = allow_changed
        self.allow_partial = allow_partial
        self._secret = store.secret()

    # ── reading ──────────────────────────────────────────────────────────────

    def pending(self) -> list[Proposal]:
        self.expire_due()
        return self.store.list(PENDING)

    def expire_due(self) -> list[int]:
        ids = self.store.expire_due()
        for pid in ids:
            self.store.log("expired", "expiry", proposal_id=pid)
        return ids

    # ── preview ──────────────────────────────────────────────────────────────

    def _load(self, proposal_id: int) -> Proposal:
        proposal = self.store.get(proposal_id)
        if proposal is None:
            raise Refused(NOT_FOUND, proposal_id, "no such proposal")
        if proposal.status == PENDING and self.store.now() >= proposal.expires_at:
            self.expire_due()
            raise Refused(EXPIRED, proposal_id, f"it expired at {proposal.expires_at}")
        if proposal.status != PENDING:
            raise Refused(NOT_PENDING, proposal_id, f"it is {proposal.status}")
        for i, req in enumerate(proposal.requests):
            try:
                self.policy.check_request(req)
            except (NotAllowed, BodyRefused) as exc:
                raise Refused(NOT_ALLOWED, proposal_id, f"request {i + 1}: {exc}") from exc
        return proposal

    def _token(self, proposal: Proposal, keep: Iterable[int], live: Mapping[str, Any]) -> str:
        message = canonical_json({"id": proposal.id, "requests": [r.as_dict() for r in proposal.requests],
                                  "keep": list(keep), "live": dict(live)})
        return hmac.new(self._secret, message.encode("utf-8"), hashlib.sha256).hexdigest()

    def _build(self, proposal_id: int) -> Preview:
        proposal = self._load(proposal_id)
        try:
            live = dict(self.adapter.snapshot(proposal.requests))
            canonical_json(live)
        except Exception as exc:  # noqa: BLE001 - any failure to read means "do not guess"
            raise Refused(STATE_UNREADABLE, proposal_id, f"{type(exc).__name__}: {exc}") from exc
        keep, dropped = [], []
        for i, req in enumerate(proposal.requests):
            reason = self.policy.recheck(req, live)
            if reason:
                dropped.append((i, reason))
            else:
                keep.append(i)
        changes = diff_state(proposal.observed, live)
        problems = []
        if changes and not self.allow_changed:
            problems.append(f"{len(changes)} thing(s) changed since this was proposed")
        if dropped and not self.allow_partial:
            problems.append(f"{len(dropped)} request(s) would no longer be sent")
        if not keep:
            problems.append("nothing would be sent")
        token = None if problems else self._token(proposal, keep, live)
        return Preview(proposal=proposal, live=live, keep=tuple(keep), dropped=tuple(dropped),
                       since_proposal=tuple(changes), problems=tuple(problems), token=token)

    def preview(self, proposal_id: int, actor: str = "approver") -> Preview:
        """Re-read live state and show exactly what confirming would send.
        Raises Refused when it cannot be previewed at all."""
        try:
            result = self._build(proposal_id)
        except Refused as exc:
            self.store.log("preview_refused", actor, proposal_id=proposal_id, ok=False,
                           detail={"code": exc.code, "detail": exc.detail})
            raise
        if result.token:
            self.store.save_preview(result.token, proposal_id, result.live, result.keep)
        self.store.log("previewed", actor, proposal_id=proposal_id,
                       detail={"confirmable": result.confirmable, "keep": list(result.keep),
                               "dropped": [list(d) for d in result.dropped],
                               "since_proposal": [c.as_dict() for c in result.since_proposal],
                               "problems": list(result.problems)})
        return result

    def preview_all(self, actor: str = "approver") -> list[Preview | Refused]:
        """A fresh preview of every pending proposal, oldest first."""
        out: list[Preview | Refused] = []
        for proposal in reversed(self.pending()):
            try:
                out.append(self.preview(proposal.id, actor))
            except Refused as exc:
                out.append(exc)
        return out

    # ── confirm ──────────────────────────────────────────────────────────────

    def confirm(self, proposal_id: int, token: str, actor: str = "approver") -> Outcome:
        """Apply the proposal if, and only if, `token` came from a preview of it
        and a fresh preview gives the same token. Raises Refused otherwise,
        having sent nothing."""
        try:
            outcome = self._confirm(proposal_id, token, actor)
        except Refused as exc:
            self.store.log("confirm_refused", actor, proposal_id=proposal_id, ok=False,
                           detail={"code": exc.code, "detail": exc.detail,
                                   "changes": [c.as_dict() for c in exc.changes]})
            raise
        return outcome

    def _confirm(self, proposal_id: int, token: str, actor: str) -> Outcome:
        shown = self.store.get_preview(token) if token else None
        if shown is None or shown["proposal_id"] != proposal_id:
            raise Refused(BAD_TOKEN, proposal_id, "that token is not from a preview of this proposal; preview it")
        fresh = self._build(proposal_id)
        if not hmac.compare_digest(fresh.token or "", token):
            if fresh.token:
                # The refusal shows this fresh preview, so its token is a real one.
                self.store.save_preview(fresh.token, proposal_id, fresh.live, fresh.keep)
            changes = diff_state(shown["live"], fresh.live)
            what = (f"{len(changes)} thing(s) changed since your preview" if changes
                    else "the requests or what would be sent changed since your preview")
            raise Refused(STALE, proposal_id, f"{what}; nothing was sent", preview=fresh, changes=changes)
        if not self.store.claim(proposal_id, actor):
            raise Refused(CLAIMED_ELSEWHERE, proposal_id, "another approval or a rejection got there first")
        self.store.log("claimed", actor, proposal_id=proposal_id, detail={"keep": list(fresh.keep)})
        ok, results, error = self._apply_all(fresh, actor)
        self.store.record_result(proposal_id, ok=ok, results=results, error=error)
        self.store.log("executed" if ok else "failed", actor, proposal_id=proposal_id, ok=ok,
                       detail={"error": error})
        return Outcome(proposal_id=proposal_id, ok=ok, results=tuple(results), error=error)

    def _apply_all(self, preview: Preview, actor: str) -> tuple[bool, list[dict[str, Any]], str | None]:
        dropped = dict(preview.dropped)
        results: list[dict[str, Any]] = []
        failed, error = False, None
        pid = preview.proposal.id
        for i, req in enumerate(preview.proposal.requests):
            row: dict[str, Any] = {"index": i, **req.as_dict(), "sent": False, "ok": None, "detail": None}
            results.append(row)
            if i in dropped:
                row["detail"] = f"not sent: {dropped[i]}"
                continue
            if failed:
                row["detail"] = "not sent: an earlier request failed"
                continue
            try:
                self.policy.check_request(req)
            except (NotAllowed, BodyRefused) as exc:
                row["detail"] = f"refused before sending: {exc}"
                failed, error = True, f"request {i + 1} refused: {exc}"
                continue
            try:
                result = self.adapter.apply(req)
            except Exception as exc:  # noqa: BLE001 - the target may or may not have acted
                row.update(sent=True, ok=None,
                           detail=f"{type(exc).__name__}: {exc} (outcome unknown; NOT retried)")
                failed, error = True, f"request {i + 1}: outcome unknown ({type(exc).__name__})"
                self.store.log("applied", actor, proposal_id=pid, ok=False, detail=row)
                continue
            row.update(sent=True, ok=bool(result.ok), detail=result.detail)
            self.store.log("applied", actor, proposal_id=pid, ok=bool(result.ok), detail=row)
            if not result.ok:
                failed, error = True, f"request {i + 1} failed: {result.detail}"
        return not failed, results, error

    def confirm_many(self, items: Iterable[tuple[int, str]], actor: str = "approver") -> list[Outcome | Refused]:
        """Confirm each (id, token) on its own terms: one stale preview refuses
        that proposal only."""
        out: list[Outcome | Refused] = []
        for proposal_id, token in items:
            try:
                out.append(self.confirm(proposal_id, token, actor))
            except Refused as exc:
                out.append(exc)
        return out

    # ── reject ───────────────────────────────────────────────────────────────

    def reject(self, proposal_id: int, actor: str = "approver", note: str | None = None) -> bool:
        ok = self.store.reject(proposal_id, actor)
        self.store.log("rejected" if ok else "reject_refused", actor, proposal_id=proposal_id, ok=ok,
                       detail={"note": note} if note else None)
        return ok
