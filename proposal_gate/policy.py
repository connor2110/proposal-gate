"""What a project lets an agent reach: an allowlist of reads and of actions.

This is an ALLOWLIST, not a denylist. A target system grows endpoints; a list of
"the dangerous ones" is always one forgotten line away from exposing the next.
Here an endpoint is unreachable until a project declares it.

A project declares three things:

* `params`: a regex for every path placeholder (`{sku}`, `{event_id}`, ...).
  Values are formatted into a path, so the patterns are strict: a value
  holding `/`, `..`, `?` or `%` could otherwise steer a request elsewhere.
* `reads`: the `Endpoint`s (GET only) the agent's read tools may call, each with
  the query keys it may carry.
* `actions`: the `Action`s a proposal may contain. Each names one method and
  path template, the body keys it requires and allows, an optional `check` on
  the body (an endpoint that does a safe thing or an unsafe one depending on
  its body is the reason this exists), and an optional `recheck` against live
  state at approval time.

Every request is checked against the policy when it is proposed, again when a
human previews it, and again immediately before it is applied. The queue is a
file; the row a human approves is never trusted to be the row that was proposed.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from .model import Request

_PLACEHOLDER = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")


class NotAllowed(Exception):
    """A request outside the policy. Raised before anything is sent."""


class BodyRefused(ValueError):
    """A body that must not be sent. A ValueError, so a tool layer can report
    it to the agent like any other bad input."""


# A body check: (body, path params) -> None, raising BodyRefused or ValueError.
BodyCheck = Callable[[Mapping[str, Any], Mapping[str, str]], None]
# A live recheck: (request, live snapshot) -> None to keep it, or the reason to drop it.
Recheck = Callable[[Request, Mapping[str, Any]], "str | None"]


@dataclass(frozen=True)
class Endpoint:
    """A readable endpoint: GET `template`, with at most the `query` keys."""

    template: str
    query: frozenset[str] = field(default_factory=frozenset)
    method: str = "GET"

    def __post_init__(self) -> None:
        if self.method.upper() != "GET":
            raise ValueError("read endpoints are GET only; a write is an Action, and only approval sends it")
        object.__setattr__(self, "query", frozenset(self.query))


@dataclass(frozen=True)
class Action:
    """A write the agent may PROPOSE (never send)."""

    name: str
    method: str
    path: str
    required: frozenset[str] = field(default_factory=frozenset)
    optional: frozenset[str] = field(default_factory=frozenset)
    check: BodyCheck | None = None
    recheck: Recheck | None = None
    description: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "method", self.method.upper())
        object.__setattr__(self, "required", frozenset(self.required))
        object.__setattr__(self, "optional", frozenset(self.optional))
        if not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", self.name):
            raise ValueError(f"action name {self.name!r} must be lower_snake_case")


def _template_regex(template: str, params: Mapping[str, str]) -> re.Pattern[str]:
    out = []
    for part in re.split(r"(\{[A-Za-z_][A-Za-z0-9_]*\})", template):
        if part.startswith("{") and part.endswith("}"):
            name = part[1:-1]
            if name not in params:
                raise KeyError(f"no pattern declared for {{{name}}} in {template}")
            out.append(f"(?P<{name}>{params[name]})")
        else:
            out.append(re.escape(part))
    return re.compile("".join(out) + r"\Z")


class Policy:
    """The allowlist. Built once, at import time of the project's config, so a
    mistake in it (an unknown placeholder, a duplicate action) fails at start."""

    def __init__(self, *, params: Mapping[str, str], reads: Iterable[Endpoint] = (),
                 actions: Iterable[Action] = ()) -> None:
        self.params = dict(params)
        for name, pattern in self.params.items():
            re.compile(pattern)
            if re.fullmatch(pattern, "..") or re.fullmatch(pattern, "a/b"):
                raise ValueError(f"the pattern for {{{name}}} accepts '..' or '/', which could change the route")
        self.reads = tuple(reads)
        self.actions: dict[str, Action] = {}
        for action in actions:
            if action.name in self.actions:
                raise ValueError(f"action {action.name!r} is declared twice")
            self.actions[action.name] = action
        self._read_res = [(e, _template_regex(e.template, self.params)) for e in self.reads]
        self._action_res = {a.name: _template_regex(a.path, self.params) for a in self.actions.values()}

    # ── paths ────────────────────────────────────────────────────────────────

    def build_path(self, template: str, **values: Any) -> str:
        """Fill a template, refusing any value that does not match its pattern."""

        def fill(match: re.Match[str]) -> str:
            name = match.group(1)
            if name not in self.params:
                raise KeyError(f"no pattern declared for {{{name}}}")
            value = str(values.get(name, ""))
            if not re.fullmatch(self.params[name], value):
                raise ValueError(f"{name} {value!r} is not a valid {name.replace('_', ' ')}")
            return value

        return _PLACEHOLDER.sub(fill, template)

    # ── reads ────────────────────────────────────────────────────────────────

    def check_read(self, method: str, path: str, query_keys: Iterable[str] = ()) -> Endpoint:
        """The read endpoint this request is, or NotAllowed."""
        if method.upper() != "GET":
            raise NotAllowed(f"reads are GET only, not {method}")
        for endpoint, regex in self._read_res:
            if regex.match(path):
                extra = set(query_keys) - endpoint.query
                if extra:
                    raise NotAllowed(f"GET {path} does not take {sorted(extra)}")
                return endpoint
        raise NotAllowed(f"GET {path} is not on the read allowlist")

    # ── actions ──────────────────────────────────────────────────────────────

    def action(self, name: str) -> Action:
        try:
            return self.actions[name]
        except KeyError:
            raise NotAllowed(f"there is no action {name!r}") from None

    def request(self, action_name: str, body: Mapping[str, Any] | None = None, **path_params: Any) -> Request:
        """Build a checked request for `action_name`. Raises ValueError for a bad
        parameter, NotAllowed or BodyRefused for anything off the policy."""
        action = self.action(action_name)
        req = Request(action=action.name, method=action.method,
                      path=self.build_path(action.path, **path_params), body=dict(body or {}))
        self.check_request(req)
        return req

    def check_request(self, req: Request) -> Action:
        """Refuse a request unless it is exactly one declared action: the same
        method, a path its template matches, and a body with the right keys
        that passes the action's check. Returns the Action."""
        action = self.action(req.action)
        if req.method.upper() != action.method:
            raise NotAllowed(f"{req.action} is {action.method}, not {req.method}")
        match = self._action_res[action.name].match(req.path)
        if match is None:
            raise NotAllowed(f"{req.method} {req.path} is not what {req.action} may reach ({action.path})")
        body = req.body
        if not isinstance(body, Mapping):
            raise BodyRefused(f"{req.action} needs a JSON object body")
        keys = set(body)
        if not action.required <= keys or not keys <= action.required | action.optional:
            raise BodyRefused(f"{req.action} body must have {sorted(action.required)} and at most "
                              f"{sorted(action.required | action.optional)}, not {sorted(keys)}")
        if action.check is not None:
            try:
                action.check(body, match.groupdict())
            except BodyRefused:
                raise
            except (ValueError, TypeError, KeyError) as exc:
                raise BodyRefused(f"{req.action} body refused: {exc}") from exc
        return action

    def recheck(self, req: Request, live: Mapping[str, Any]) -> str | None:
        """The reason to drop `req` given the live state, or None to keep it."""
        action = self.action(req.action)
        if action.recheck is None:
            return None
        return action.recheck(req, live)

    def params_of(self, req: Request) -> dict[str, str]:
        """The path parameters of a checked request."""
        match = self._action_res[self.action(req.action).name].match(req.path)
        if match is None:
            raise NotAllowed(f"{req.method} {req.path} is not what {req.action} may reach")
        return match.groupdict()
