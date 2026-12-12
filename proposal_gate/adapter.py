"""The two things proposal-gate needs from a target system.

`StateReader.snapshot(requests)` returns the CURRENT state that matters for
these requests, as plain JSON-able data. It is called when a proposal is made
(that copy is stored as `observed`), at every preview, and again at confirm.
Comparing those copies is how the gate notices that the world moved.

`Adapter.apply(request)` performs one request and says whether it worked. Only
the approval side holds an Adapter. The agent side (the MCP server, the
proposal tools) is given a StateReader and nothing else, so the process a
model talks to has no way to write even if every other check failed.

Rules for implementers:

* `snapshot` must never guess. If the target cannot be read, raise (any
  exception; `StateUnavailable` is provided). The gate then refuses to preview
  rather than approving against a stale or empty picture.
* Keep the snapshot scoped to what the requests touch (the rows, the record,
  the version numbers). Anything in it that changes blocks a confirm; anything
  left out cannot be noticed.
* `apply` is called at most once per request and is never retried. If it
  raises, the outcome is recorded as unknown, because a timeout does not mean
  the target did not act.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

from .model import Request


class StateUnavailable(Exception):
    """The target's state could not be read. Nothing is approved on a guess."""


@dataclass(frozen=True)
class ApplyResult:
    """What the target said about one applied request."""

    ok: bool
    detail: str = ""


@runtime_checkable
class StateReader(Protocol):
    def snapshot(self, requests: Sequence[Request]) -> Mapping[str, Any]:
        """The live state relevant to `requests`. Raise if it cannot be read."""
        ...


@runtime_checkable
class Adapter(StateReader, Protocol):
    def apply(self, request: Request) -> ApplyResult:
        """Perform one request, once. Raise only if the outcome is unknown."""
        ...
