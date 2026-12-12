"""The whole story in one process, printed step by step.

    python -m examples.inventory.demo

An agent reads the inventory and proposes three changes. A person approves the
first. A delivery arrives before they get to the second, and the preview shows
it. A colleague changes a price between the person's preview of the third and
their click on Approve, and the confirm sends nothing.
"""

from __future__ import annotations

import tempfile
from collections.abc import Callable
from pathlib import Path

from proposal_gate import Approver, GuardedReader, NotAllowed, Proposer, Refused, Store

from .adapter import InventoryAdapter
from .agent_tools import build_tools, service_transport
from .policy import POLICY, InventoryState
from .service import SEED, InventoryService


def run(data_dir: Path, say: Callable[[str], None] = print) -> dict:
    service = InventoryService(data_dir / "inventory.json", items=SEED)
    store = Store(data_dir / "queue.db")

    # The agent's side: reads and proposals only.
    reader = GuardedReader(POLICY, service_transport(service))
    proposer = Proposer(POLICY, store, InventoryState(service), proposed_by="agent")
    tools = {t.tool_name: t.fn for t in build_tools(reader, proposer)}
    # The person's side: the only object holding something that can write.
    approver = Approver(POLICY, store, InventoryAdapter(service))

    say("1. The agent reads the inventory and proposes three changes.")
    low = tools["list_items"](below=5)
    say("   low stock: " + ", ".join(f"{r['sku']}={r['quantity']}" for r in low))
    p1 = tools["propose_set_quantity"]("gizmo", 20, "Only 4 left.")["proposal_id"]
    p2 = tools["propose_retire_items"](["gadget", "doohickey"], "No stock for a while.")["proposal_id"]
    p3 = tools["propose_set_price"]("widget", 549, "Supplier price went up.")["proposal_id"]
    say(f"   queued #{p1}, #{p2}, #{p3}; the inventory is unchanged: gizmo={service.item('gizmo')['quantity']}")

    say("2. It also tries things the policy does not allow.")
    for attempt, call in [
        ("reset the whole inventory", lambda: POLICY.request("reset")),
        ("set a negative quantity", lambda: tools["propose_set_quantity"]("gizmo", -5, "")),
        ("read a path outside the allowlist", lambda: tools["get_item"]("../admin/reset")),
    ]:
        try:
            call()
            say(f"   {attempt}: ALLOWED (this should not happen)")
        except (NotAllowed, ValueError) as exc:
            say(f"   {attempt}: refused ({exc})")

    say(f"3. A person previews #{p1}: nothing has moved, so it can be confirmed.")
    preview = approver.preview(p1, "person")
    say(f"   confirmable={preview.confirmable}, would send {len(preview.keep)} request(s)")
    outcome = approver.confirm(p1, preview.token or "", "person")
    say(f"   confirmed: ok={outcome.ok}; gizmo is now {service.item('gizmo')['quantity']}")

    say(f"4. A delivery of 6 doohickeys arrives. Then the person previews #{p2}.")
    service.outside_change("doohickey", quantity=6)
    preview = approver.preview(p2, "person")
    for change in preview.since_proposal:
        say(f"   changed since proposal: {change}")
    for index, why in preview.dropped:
        say(f"   request {index + 1} would not be sent: {why}")
    say(f"   confirmable={preview.confirmable}: {'; '.join(preview.problems)}")
    approver.reject(p2, "person", "Doohickey is back in stock; re-propose gadget alone.")
    say(f"   rejected #{p2}; both items are still there: "
        f"gadget={service.item('gadget') is not None}, doohickey={service.item('doohickey') is not None}")

    say(f"5. The person previews #{p3} and is about to approve when a colleague sets the price to 529.")
    preview = approver.preview(p3, "person")
    token = preview.token or ""
    service.outside_change("widget", price_cents=529)
    try:
        approver.confirm(p3, token, "person")
        say("   confirmed (this should not happen)")
    except Refused as exc:
        say(f"   confirm refused [{exc.code}]: {exc.detail}")
        for change in exc.changes:
            say(f"   changed since the preview: {change}")
    say(f"   the price is still {service.item('widget')['price_cents']}: nothing was sent")
    approver.reject(p3, "person")

    say("6. The audit log, oldest first:")
    rows = list(reversed(store.audit(limit=100)))
    for row in rows:
        if row["event"] != "tool_call":
            say(f"   {row['event']:<16} #{row['proposal_id'] or '-':<3} by {row['actor']:<7} ok={row['ok']}")
    return {"p1": p1, "p2": p2, "p3": p3, "statuses": {p.id: p.status for p in store.list()}}


def main() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        run(Path(tmp))


if __name__ == "__main__":
    main()
