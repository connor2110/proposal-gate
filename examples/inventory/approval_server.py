"""The person's process: the approval page over the inventory.

    python -m examples.inventory.approval_server --seed     (then open http://127.0.0.1:8765)

`--seed` resets PG_DEMO_DIR (default ./.demo) to a fresh inventory, queues three
proposals as the agent would, and makes one outside change, so the page has
something to show: one clean proposal, one whose item was restocked after it was
proposed, and one that is fine until someone changes a price while you look.
Without `--seed` it serves whatever the agent server has queued.

It binds to 127.0.0.1 only. Anything that can POST to it can approve.
"""

from __future__ import annotations

import argparse
import os
import shutil
from pathlib import Path

from proposal_gate import Approver, GuardedReader, Proposer, Store
from proposal_gate.web.app import create_app

from .adapter import InventoryAdapter
from .agent_tools import build_tools, service_transport
from .policy import POLICY, InventoryState
from .service import SEED, InventoryService


def seed(data_dir: Path) -> None:
    if data_dir.exists():
        shutil.rmtree(data_dir)
    data_dir.mkdir(parents=True)
    service = InventoryService(data_dir / "inventory.json", items=SEED)
    store = Store(data_dir / "queue.db")
    proposer = Proposer(POLICY, store, InventoryState(service), proposed_by="agent")
    tools = {t.tool_name: t.fn for t in build_tools(GuardedReader(POLICY, service_transport(service)), proposer)}
    tools["propose_set_quantity"]("gizmo", 20, "Only 4 left and it sells about 5 a week.")
    tools["propose_retire_items"](["gadget", "doohickey"], "Both have had no stock for a while.")
    tools["propose_set_price"]("widget", 549, "Supplier price went up 10%.")
    service.outside_change("doohickey", quantity=6)  # a delivery arrives after the agent proposed


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--seed", action="store_true", help="reset the demo data and queue three proposals")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    data_dir = Path(os.environ.get("PG_DEMO_DIR", ".demo"))
    if args.seed:
        seed(data_dir)
    data_dir.mkdir(parents=True, exist_ok=True)
    service = InventoryService(data_dir / "inventory.json")
    approver = Approver(POLICY, Store(data_dir / "queue.db"), InventoryAdapter(service))

    import uvicorn

    uvicorn.run(create_app(approver, title="Inventory approvals"), host="127.0.0.1", port=args.port)


if __name__ == "__main__":
    main()
