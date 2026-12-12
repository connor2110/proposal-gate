"""An MCP server template: a project's read tools and propose tools, nothing else.

A project writes plain functions, marks each one `read` or `propose`, and calls
`build_server`. Each tool is wrapped so that every call is appended to the
audit log and an anticipated failure (a bad parameter, a request off the
allowlist, an unreadable target) reaches the model as a tool error carrying the
message, not a crash.

Annotations (read-only for reads; non-destructive for proposals, since queueing
changes nothing outside the gate's own queue) are HINTS a client may show or
ignore. The guarantees are elsewhere: the policy is checked before every read
and on every proposal, and there is no tool that previews, confirms, rejects or
applies anything. Build the server process from a `Proposer` and a
`GuardedReader`; never give it an `Approver` or an `Adapter`.

The official MCP Python SDK is an optional dependency
(`pip install "proposal-gate[mcp]"`). This module imports it only inside
`build_server`, so the wrapping and the tests of the tool functions need none.

Running the agent: start the agent (and through it, this server) with an
environment built from nothing (`proposal_gate.sandbox.minimal_env`), holding the
queue path and read-only settings, and no credential that can write to the
target. The approval process is the only one that holds that.
"""

from __future__ import annotations

import functools
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from .adapter import StateUnavailable
from .policy import NotAllowed
from .store import Store

READ = "read"
PROPOSE = "propose"


class ToolFailure(Exception):
    """An anticipated failure, with a message meant for the model."""


@dataclass(frozen=True)
class Tool:
    fn: Callable[..., Any]
    kind: str
    name: str | None = None
    description: str | None = None

    def __post_init__(self) -> None:
        if self.kind not in (READ, PROPOSE):
            raise ValueError(f"a tool is {READ!r} or {PROPOSE!r}, not {self.kind!r}")

    @property
    def tool_name(self) -> str:
        return self.name or self.fn.__name__

    @property
    def tool_description(self) -> str:
        return self.description or (self.fn.__doc__ or "").strip()


def read(fn: Callable[..., Any]) -> Tool:
    return Tool(fn, READ)


def propose(fn: Callable[..., Any]) -> Tool:
    return Tool(fn, PROPOSE)


def guarded(tool: Tool, store: Store, actor: str = "agent",
            error_cls: type[Exception] = ToolFailure) -> Callable[..., Any]:
    """`tool.fn` with an audit row per call and failures turned into `error_cls`.
    The signature is kept (functools.wraps), so an SDK derives the same schema."""

    @functools.wraps(tool.fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        start = time.monotonic()
        detail: dict[str, Any] = {"tool": tool.tool_name, "kind": tool.kind, "arguments": kwargs or list(args)}
        try:
            result = tool.fn(*args, **kwargs)
        except (ValueError, NotAllowed, StateUnavailable) as exc:
            detail.update(ms=round((time.monotonic() - start) * 1000, 1), error=str(exc))
            store.log("tool_call", actor, ok=False, detail=detail)
            raise error_cls(str(exc)) from exc
        except Exception as exc:  # noqa: BLE001 - never leak a traceback to the model
            detail.update(ms=round((time.monotonic() - start) * 1000, 1), error=f"{type(exc).__name__}: {exc}")
            store.log("tool_call", actor, ok=False, detail=detail)
            raise error_cls(f"{tool.tool_name} failed ({type(exc).__name__})") from exc
        detail["ms"] = round((time.monotonic() - start) * 1000, 1)
        store.log("tool_call", actor, detail=detail)
        return result

    return wrapper


def _sdk() -> tuple[Any, type[Exception], Any]:
    """(server class, ToolError, ToolAnnotations) from whichever SDK is installed."""
    try:
        from mcp.types import ToolAnnotations
    except ImportError as exc:  # pragma: no cover - exercised only without the extra
        raise RuntimeError('the MCP server needs the MCP SDK: pip install "proposal-gate[mcp]"') from exc
    try:  # SDK 2.x
        from mcp.server.mcpserver import MCPServer as Server
        from mcp.server.mcpserver.exceptions import ToolError
    except ImportError:  # pragma: no cover - SDK 1.x
        from mcp.server.fastmcp import FastMCP as Server
        from mcp.server.fastmcp.exceptions import ToolError
    return Server, ToolError, ToolAnnotations


def build_server(*, name: str, instructions: str, tools: Iterable[Tool], store: Store, actor: str = "agent") -> Any:
    """An MCP server exposing exactly `tools`. Run it with `.run("stdio")`."""
    server_cls, tool_error, annotations_cls = _sdk()
    hints = {
        READ: annotations_cls(readOnlyHint=True, openWorldHint=True),
        PROPOSE: annotations_cls(readOnlyHint=False, destructiveHint=False, idempotentHint=False,
                                 openWorldHint=False),
    }
    server = server_cls(name=name, instructions=instructions)
    seen = set()
    for tool in tools:
        if tool.tool_name in seen:
            raise ValueError(f"two tools are called {tool.tool_name!r}")
        seen.add(tool.tool_name)
        server.add_tool(guarded(tool, store, actor, tool_error), name=tool.tool_name,
                        description=tool.tool_description, annotations=hints[tool.kind])
    return server
