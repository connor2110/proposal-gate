import asyncio
import os
import subprocess
import sys
from pathlib import Path

import pytest

from examples.inventory import demo
from examples.inventory.agent_tools import build_tools, service_transport
from examples.inventory.policy import POLICY, InventoryState
from examples.inventory.service import InventoryService
from proposal_gate import GuardedReader, NotAllowed, Proposer, Store
from proposal_gate.mcp_server import PROPOSE, READ, ToolFailure, guarded
from proposal_gate.sandbox import minimal_env

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def inventory(tmp_path):
    service = InventoryService()
    store = Store(tmp_path / "q.db")
    proposer = Proposer(POLICY, store, InventoryState(service))
    tools = build_tools(GuardedReader(POLICY, service_transport(service)), proposer)
    return service, store, {t.tool_name: t for t in tools}


def test_demo_story(tmp_path):
    lines = []
    result = demo.run(tmp_path, lines.append)
    text = "\n".join(lines)
    assert result["statuses"] == {result["p1"]: "executed", result["p2"]: "rejected", result["p3"]: "rejected"}
    assert "changed since proposal: item:doohickey.quantity: 0 -> 6" in text
    assert "confirm refused [stale]" in text and "the price is still 529" in text
    assert "ALLOWED" not in text and "should not happen" not in text


def test_guarded_tools_audit_and_report_errors(inventory):
    service, store, tools = inventory
    get_item = guarded(tools["get_item"], store)
    assert get_item(sku="widget")["quantity"] == 10
    with pytest.raises(ToolFailure, match="not a valid sku"):
        get_item(sku="../admin/reset")
    propose = guarded(tools["propose_set_quantity"], store)
    out = propose(sku="widget", quantity=3, reason="r")
    assert out["status"] == "pending" and service.item("widget")["quantity"] == 10
    with pytest.raises(ToolFailure):
        propose(sku="widget", quantity=True, reason="r")
    calls = [r for r in store.audit() if r["event"] == "tool_call"]
    assert [c["ok"] for c in calls] == [False, True, False, True]


def test_reader_never_reaches_off_policy_paths(inventory):
    service, _, _ = inventory
    reader = GuardedReader(POLICY, service_transport(service))
    with pytest.raises(NotAllowed):
        reader.get("/admin/reset")
    with pytest.raises(NotAllowed):
        reader.get("/items", query={"drop": 1})


def test_mcp_server_lists_exactly_the_tools(inventory):
    pytest.importorskip("mcp")
    from proposal_gate.mcp_server import build_server

    _, store, tools = inventory
    server = build_server(name="inventory", instructions="x", tools=tools.values(), store=store)
    listed = asyncio.run(server.list_tools())
    names = {t.name for t in listed}
    assert names == set(tools)
    by_name = {t.name: t for t in listed}
    for name, tool in tools.items():
        hint = by_name[name].annotations
        if tool.kind == READ:
            assert _hint(hint, "read_only_hint", "readOnlyHint") is True
        else:
            assert tool.kind == PROPOSE and _hint(hint, "destructive_hint", "destructiveHint") is False
    assert not any(word in n for n in names for word in ("approve", "confirm", "apply", "reject"))


def _hint(annotations, snake, camel):
    return getattr(annotations, snake, getattr(annotations, camel, None))


def test_agent_process_never_loads_the_write_side():
    code = ("import sys; import examples.inventory.agent_server as s; "
            "print('examples.inventory.adapter' in sys.modules, 'proposal_gate.web.app' in sys.modules)")
    env = minimal_env({"PYTHONPATH": str(ROOT)})
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, capture_output=True, text=True,
                         timeout=120)
    assert out.returncode == 0, out.stderr
    assert out.stdout.split() == ["False", "False"]


def test_minimal_env_copies_nothing_it_was_not_told_to():
    environ = {"PATH": "/bin", "TARGET_WRITE_TOKEN": "secret", "HOME": "/h", "SYSTEMROOT": "C:\\W"}
    env = minimal_env({"QUEUE": "q.db"}, environ=environ)
    assert "TARGET_WRITE_TOKEN" not in env and env["QUEUE"] == "q.db" and env["PATH"] == "/bin"
    assert "secret" not in env.values()
    with pytest.raises(TypeError):
        minimal_env({"N": 1}, environ={})
    assert os.environ is not env
