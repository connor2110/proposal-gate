"""A read client that checks the policy before every request.

The project supplies the transport (an HTTP GET, a database query, a function
call); this wrapper builds the path from a template with validated parameters,
checks method, path and query keys against `Policy.reads` with the FINAL values,
and only then calls the transport. There is no write method. A tool that built
the wrong path is refused rather than sent.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from .policy import Policy

# (path, query) -> decoded response
Transport = Callable[[str, Mapping[str, Any]], Any]


class GuardedReader:
    def __init__(self, policy: Policy, transport: Transport) -> None:
        self.policy = policy
        self._transport = transport

    def get(self, template: str, path_params: Mapping[str, Any] | None = None,
            query: Mapping[str, Any] | None = None) -> Any:
        """GET an allowlisted endpoint. Raises ValueError for a malformed
        parameter and NotAllowed for anything off the read allowlist."""
        path = self.policy.build_path(template, **dict(path_params or {}))
        params = {k: v for k, v in (query or {}).items() if v is not None}
        self.policy.check_read("GET", path, params.keys())
        return self._transport(path, params)
