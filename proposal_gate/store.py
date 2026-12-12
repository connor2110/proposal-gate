"""The SQLite queue: proposals, issued previews, and an append-only audit log.

Its own file on purpose, never the target's database: the queue is the one
thing an agent can write to, and a proposal is a note asking for an action,
not an action.

Lifecycle, one way only:

    pending --claim--> executing --> executed | failed
       |--reject-----> rejected
       `--expire-----> expired

`claim` moves pending -> executing in ONE conditional UPDATE (and only while
the proposal has not expired), so of two approvals racing on the same id
exactly one wins. A claimed proposal is never claimable again, whatever happens
next, including a crash between the claim and the result: it stays
`executing` for a human to look at rather than running twice. At most once,
never "at least once".

The audit log is append-only in the database itself: triggers abort any UPDATE
or DELETE on it. Anyone who can write the file can still replace it, so this
guards against bugs and casual edits, not against an attacker with the file.
"""

from __future__ import annotations

import json
import secrets
import sqlite3
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .model import EXECUTED, EXECUTING, EXPIRED, FAILED, PENDING, REJECTED, Proposal, Request, canonical_json

Clock = Callable[[], datetime]

_TEXT_MAX = 2000
_RESULT_MAX = 4000

_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS proposals (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        created_at TEXT NOT NULL,
        expires_at TEXT NOT NULL,
        proposed_by TEXT NOT NULL,
        summary TEXT NOT NULL,
        reason TEXT,
        requests TEXT NOT NULL,
        observed TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'pending',
        decided_at TEXT,
        decided_by TEXT,
        executed_at TEXT,
        results TEXT,
        error TEXT
    )""",
    """CREATE TABLE IF NOT EXISTS previews (
        token TEXT PRIMARY KEY,
        proposal_id INTEGER NOT NULL,
        created_at TEXT NOT NULL,
        live TEXT NOT NULL,
        keep TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS audit (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        at TEXT NOT NULL,
        actor TEXT NOT NULL,
        event TEXT NOT NULL,
        proposal_id INTEGER,
        ok INTEGER NOT NULL DEFAULT 1,
        detail TEXT
    )""",
    """CREATE TRIGGER IF NOT EXISTS audit_no_update BEFORE UPDATE ON audit
       BEGIN SELECT RAISE(ABORT, 'the audit log is append-only'); END""",
    """CREATE TRIGGER IF NOT EXISTS audit_no_delete BEFORE DELETE ON audit
       BEGIN SELECT RAISE(ABORT, 'the audit log is append-only'); END""",
)


class PendingCapReached(ValueError):
    """The queue already holds its most pending proposals. A ValueError, so a
    proposal tool reports it to the agent as an ordinary refusal."""

    def __init__(self, pending: int) -> None:
        self.pending = pending
        super().__init__(f"the queue already holds {pending} pending proposals; a person must decide some "
                         "first. Nothing was queued.")


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat(timespec="microseconds")


def _clip(text: str | None, limit: int = _TEXT_MAX) -> str | None:
    return None if text is None else str(text)[:limit]


class Store:
    """The queue and the log over one SQLite file (":memory:" is not supported:
    every call opens its own connection, so that two processes can share it)."""

    def __init__(self, path: str | Path, *, clock: Clock = utcnow) -> None:
        self.path = str(path)
        self.clock = clock
        with self._tx() as conn:
            for ddl in _SCHEMA:
                conn.execute(ddl)

    def _connect(self) -> sqlite3.Connection:
        # The agent's MCP server and the approval API may hold the file at the
        # same time; WAL plus a busy timeout makes them wait rather than fail.
        conn = sqlite3.connect(self.path, timeout=5, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        return conn

    @contextmanager
    def _tx(self, immediate: bool = False) -> Iterator[sqlite3.Connection]:
        with closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE" if immediate else "BEGIN")
            try:
                yield conn
            except BaseException:
                conn.execute("ROLLBACK")
                raise
            conn.execute("COMMIT")

    def now(self) -> str:
        return iso(self.clock())

    # ── the preview secret ───────────────────────────────────────────────────

    def secret(self) -> bytes:
        """A random key, made once per queue file, that preview tokens are an
        HMAC under: a client cannot compute a valid token without asking for a
        preview. Kept in the file, so every approval process sharing the queue
        agrees on it."""
        with self._tx(immediate=True) as conn:
            row = conn.execute("SELECT value FROM meta WHERE key = 'preview_secret'").fetchone()
            if row is None:
                value = secrets.token_hex(32)
                conn.execute("INSERT INTO meta (key, value) VALUES ('preview_secret', ?)", (value,))
            else:
                value = row["value"]
        return bytes.fromhex(value)

    # ── proposals ────────────────────────────────────────────────────────────

    def pending_count(self) -> int:
        with closing(self._connect()) as conn:
            return int(conn.execute("SELECT COUNT(*) FROM proposals WHERE status = ? AND expires_at > ?",
                                    (PENDING, self.now())).fetchone()[0])

    def add_proposal(self, *, requests: Sequence[Request], summary: str, proposed_by: str,
                     observed: Mapping[str, Any], ttl: timedelta, reason: str | None = None,
                     max_pending: int | None = None) -> int:
        """Queue a proposal and return its id. Does nothing else. With
        `max_pending`, the count and the insert are one write transaction."""
        if not requests:
            raise ValueError("a proposal needs at least one request")
        now = self.clock()
        with self._tx(immediate=True) as conn:
            if max_pending is not None:
                pending = conn.execute("SELECT COUNT(*) FROM proposals WHERE status = ? AND expires_at > ?",
                                       (PENDING, iso(now))).fetchone()[0]
                if pending >= max_pending:
                    raise PendingCapReached(pending)
            cur = conn.execute(
                "INSERT INTO proposals (created_at, expires_at, proposed_by, summary, reason, requests, observed) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (iso(now), iso(now + ttl), _clip(proposed_by, 200), _clip(summary), _clip(reason),
                 canonical_json([r.as_dict() for r in requests]), canonical_json(dict(observed))))
            assert cur.lastrowid is not None
            return int(cur.lastrowid)

    def get(self, proposal_id: int) -> Proposal | None:
        with closing(self._connect()) as conn:
            row = conn.execute("SELECT * FROM proposals WHERE id = ?", (int(proposal_id),)).fetchone()
        return _proposal(row) if row else None

    def list(self, status: str | None = None, limit: int = 100) -> list[Proposal]:
        """Newest first, optionally of one status."""
        sql, args = "SELECT * FROM proposals", []
        if status:
            sql += " WHERE status = ?"
            args.append(status)
        sql += " ORDER BY id DESC LIMIT ?"
        args.append(int(limit))
        with closing(self._connect()) as conn:
            return [_proposal(r) for r in conn.execute(sql, args).fetchall()]

    def claim(self, proposal_id: int, decided_by: str) -> bool:
        """pending -> executing, atomically, only if not expired. True if THIS
        call got it."""
        now = self.now()
        with self._tx() as conn:
            cur = conn.execute(
                "UPDATE proposals SET status = ?, decided_at = ?, decided_by = ? "
                "WHERE id = ? AND status = ? AND expires_at > ?",
                (EXECUTING, now, _clip(decided_by, 200), int(proposal_id), PENDING, now))
            return cur.rowcount == 1

    def record_result(self, proposal_id: int, *, ok: bool, results: Sequence[Mapping[str, Any]],
                      error: str | None = None) -> bool:
        """executing -> executed | failed, with a row per request."""
        rows = [{**r, "detail": _clip(r.get("detail"), _RESULT_MAX)} for r in results]
        with self._tx() as conn:
            cur = conn.execute(
                "UPDATE proposals SET status = ?, executed_at = ?, results = ?, error = ? "
                "WHERE id = ? AND status = ?",
                (EXECUTED if ok else FAILED, self.now(), canonical_json(rows), _clip(error),
                 int(proposal_id), EXECUTING))
            return cur.rowcount == 1

    def reject(self, proposal_id: int, decided_by: str) -> bool:
        """pending -> rejected. True if it was pending."""
        with self._tx() as conn:
            cur = conn.execute(
                "UPDATE proposals SET status = ?, decided_at = ?, decided_by = ? WHERE id = ? AND status = ?",
                (REJECTED, self.now(), _clip(decided_by, 200), int(proposal_id), PENDING))
            return cur.rowcount == 1

    def expire_due(self) -> list[int]:
        """pending -> expired for every proposal past its expiry; their ids."""
        now = self.now()
        with self._tx(immediate=True) as conn:
            ids = [r[0] for r in conn.execute(
                "SELECT id FROM proposals WHERE status = ? AND expires_at <= ?", (PENDING, now))]
            conn.executemany("UPDATE proposals SET status = ?, decided_at = ?, decided_by = 'expiry' "
                             "WHERE id = ? AND status = ?", [(EXPIRED, now, i, PENDING) for i in ids])
        return ids

    # ── previews ─────────────────────────────────────────────────────────────

    def save_preview(self, token: str, proposal_id: int, live: Mapping[str, Any], keep: Sequence[int]) -> None:
        with self._tx() as conn:
            conn.execute("INSERT OR REPLACE INTO previews (token, proposal_id, created_at, live, keep) "
                         "VALUES (?, ?, ?, ?, ?)",
                         (token, int(proposal_id), self.now(), canonical_json(dict(live)),
                          canonical_json(list(keep))))

    def get_preview(self, token: str) -> dict[str, Any] | None:
        with closing(self._connect()) as conn:
            row = conn.execute("SELECT * FROM previews WHERE token = ?", (str(token),)).fetchone()
        if row is None:
            return None
        return {"token": row["token"], "proposal_id": row["proposal_id"], "created_at": row["created_at"],
                "live": json.loads(row["live"]), "keep": json.loads(row["keep"])}

    # ── audit ────────────────────────────────────────────────────────────────

    def log(self, event: str, actor: str, *, proposal_id: int | None = None, ok: bool = True,
            detail: Any = None) -> None:
        """Append one audit row. `detail` is stored as JSON."""
        text = None if detail is None else json.dumps(detail, sort_keys=True, default=str)[:_RESULT_MAX]
        with self._tx() as conn:
            conn.execute("INSERT INTO audit (at, actor, event, proposal_id, ok, detail) VALUES (?, ?, ?, ?, ?, ?)",
                         (self.now(), _clip(actor, 200), _clip(event, 100), proposal_id, 1 if ok else 0, text))

    def audit(self, limit: int = 100, proposal_id: int | None = None) -> list[dict[str, Any]]:
        """Newest first."""
        sql, args = "SELECT * FROM audit", []
        if proposal_id is not None:
            sql += " WHERE proposal_id = ?"
            args.append(int(proposal_id))
        sql += " ORDER BY id DESC LIMIT ?"
        args.append(int(limit))
        with closing(self._connect()) as conn:
            rows = conn.execute(sql, args).fetchall()
        out = []
        for row in rows:
            item = dict(row)
            item["ok"] = bool(item["ok"])
            item["detail"] = json.loads(item["detail"]) if item["detail"] else None
            out.append(item)
        return out


def _proposal(row: sqlite3.Row) -> Proposal:
    return Proposal(
        id=row["id"], created_at=row["created_at"], expires_at=row["expires_at"],
        proposed_by=row["proposed_by"], summary=row["summary"], reason=row["reason"],
        requests=tuple(Request.from_dict(r) for r in json.loads(row["requests"])),
        observed=json.loads(row["observed"]), status=row["status"], decided_at=row["decided_at"],
        decided_by=row["decided_by"], executed_at=row["executed_at"],
        results=tuple(json.loads(row["results"])) if row["results"] else (), error=row["error"])
