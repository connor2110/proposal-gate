"""Run the agent with an environment built from nothing.

The process that runs a model reads text you do not control (web pages, tickets,
emails, tool output). Whatever is in its environment, it can be talked into
printing or using. So the agent, and the MCP server it starts, should get an
environment made from an explicit list, never a copy of `os.environ` with a few
names removed: a denylist forgets the next secret someone adds.

`minimal_env` builds that list: the handful of variables an interpreter needs
to start on this platform, plus exactly what you pass in. Use it with
`subprocess.run(argv, env=minimal_env({...}))`, and pass a question as one argv
element, never through a shell.

What should be in it: the model API key (if the agent process calls the model
itself) and the gate's own settings (queue path, read-only target URL). What
should not: any credential that can WRITE to the target. Only the approval
process holds that, and it never runs a model.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Mapping

if sys.platform == "win32":  # pragma: no cover - depends on the platform
    BASE_NAMES: tuple[str, ...] = ("PATH", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "TEMP", "TMP", "COMSPEC",
                                   "PATHEXT", "USERPROFILE", "LOCALAPPDATA", "APPDATA", "PROGRAMDATA")
else:  # pragma: no cover
    BASE_NAMES = ("PATH", "HOME", "LANG", "LC_ALL", "TZ", "TMPDIR")


def minimal_env(extra: Mapping[str, str] | None = None, *, environ: Mapping[str, str] | None = None,
                base_names: tuple[str, ...] = BASE_NAMES) -> dict[str, str]:
    """The base variables (copied from `environ`, default os.environ, when set)
    plus `extra`. Nothing else is copied."""
    source = os.environ if environ is None else environ
    env = {name: source[name] for name in base_names if source.get(name)}
    env.update({"PYTHONUNBUFFERED": "1", "PYTHONDONTWRITEBYTECODE": "1", "PYTHONIOENCODING": "utf-8"})
    for name, value in (extra or {}).items():
        if not isinstance(value, str):
            raise TypeError(f"{name} must be a string")
        env[name] = value
    return env
