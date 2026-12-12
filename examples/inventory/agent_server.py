"""The agent's process: an MCP server with the inventory's read and propose tools.

    python -m examples.inventory.agent_server          (stdio; point an MCP client at it)

It is built from a GuardedReader, a Proposer and the read-only InventoryState,
and imports nothing that can write to the inventory (a test checks this in a
fresh interpreter). State lives in PG_DEMO_DIR (default ./.demo), shared with
`approval_server`.

Start it with an environment built from nothing, so it holds no write
credential even by accident, e.g.:

    from proposal_gate.sandbox import minimal_env
    subprocess.run([sys.executable, "-m", "examples.inventory.agent_server"],
                   env=minimal_env({"PG_DEMO_DIR": demo_dir, "PYTHONPATH": repo_root}))
"""

from __future__ import annotations

import os
from pathlib import Path

from proposal_gate import GuardedReader, Proposer, Store
from proposal_gate.mcp_server import build_server

from .agent_tools import build_tools, service_transport
from .policy import POLICY, InventoryState
from .service import InventoryService

INSTRUCTIONS = (
    "You can read a small inventory (list_items, get_item) and PROPOSE changes to it (quantities, prices, "
    "retiring items with no stock). Proposals are queued for a person, who previews each one against the "
    "live inventory before approving it. You cannot apply a change yourself."
)


def build(data_dir: Path):
    data_dir.mkdir(parents=True, exist_ok=True)
    service = InventoryService(data_dir / "inventory.json")
    store = Store(data_dir / "queue.db")
    reader = GuardedReader(POLICY, service_transport(service))
    proposer = Proposer(POLICY, store, InventoryState(service), proposed_by="agent")
    return build_server(name="inventory", instructions=INSTRUCTIONS, tools=build_tools(reader, proposer),
                        store=store)


def main() -> None:
    build(Path(os.environ.get("PG_DEMO_DIR", ".demo"))).run("stdio")


if __name__ == "__main__":
    main()
