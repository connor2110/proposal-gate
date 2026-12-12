import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from proposal_gate.web.app import create_app  # noqa: E402

from .conftest import set_value  # noqa: E402

H = {"X-Proposal-Gate": "1"}


@pytest.fixture
def client(approver):
    return TestClient(create_app(approver, title="Test <approvals>", identify=lambda r: "tester"))


def test_page_is_served_and_title_escaped(client):
    res = client.get("/")
    assert res.status_code == 200
    assert "Test &lt;approvals&gt;" in res.text and "<approvals>" not in res.text
    assert "frame-ancestors 'none'" in res.headers["content-security-policy"]


def test_list_preview_confirm(client, proposer, kv, store):
    pid = proposer.propose(set_value("a", 10), "set a")
    listed = client.get("/api/proposals").json()
    assert [p["id"] for p in listed] == [pid]
    preview = client.post(f"/api/proposals/{pid}/preview", headers=H).json()
    assert preview["confirmable"] and preview["requests"][0]["send"] is True
    res = client.post(f"/api/proposals/{pid}/confirm", headers=H, json={"token": preview["token"]})
    assert res.status_code == 200 and res.json()["ok"]
    assert kv.data["a"] == 10
    assert store.get(pid).decided_by == "tester"
    assert client.get("/api/proposals").json() == []
    assert client.get(f"/api/proposals/{pid}").json()["status"] == "executed"


def test_stale_confirm_is_409_with_the_diff(client, proposer, kv):
    pid = proposer.propose(set_value("a", 10), "set a")
    token = client.post(f"/api/proposals/{pid}/preview", headers=H).json()["token"]
    kv.data["a"] = 4
    res = client.post(f"/api/proposals/{pid}/confirm", headers=H, json={"token": token})
    assert res.status_code == 409
    body = res.json()
    assert body["code"] == "stale" and body["changes"][0]["after"] == 4
    assert kv.applied == []


def test_reject(client, proposer, store):
    pid = proposer.propose(set_value("a", 10), "set a")
    assert client.post(f"/api/proposals/{pid}/reject", headers=H, json={"note": "no"}).status_code == 200
    assert store.get(pid).status == "rejected"
    assert client.post(f"/api/proposals/{pid}/reject", headers=H, json={}).status_code == 409


def test_batch(client, proposer, kv):
    p1 = proposer.propose(set_value("a", 10), "a")
    p2 = proposer.propose(set_value("b", 20), "b")
    previews = client.post("/api/preview-all", headers=H).json()
    items = [{"id": p["preview"]["proposal"]["id"], "token": p["preview"]["token"]} for p in previews]
    assert [i["id"] for i in items] == [p1, p2]
    kv.data["b"] = 99
    out = client.post("/api/confirm-all", headers=H, json={"items": items}).json()
    assert out[0]["outcome"]["ok"] is True
    assert out[1]["refused"]["code"] == "stale"


def test_posts_need_the_header_and_same_origin(client, proposer, kv):
    pid = proposer.propose(set_value("a", 10), "a")
    assert client.post(f"/api/proposals/{pid}/preview").status_code == 403
    bad = {**H, "Origin": "https://elsewhere.example"}
    assert client.post(f"/api/proposals/{pid}/reject", headers=bad, json={}).status_code == 403
    good = {**H, "Origin": "http://testserver"}
    assert client.post(f"/api/proposals/{pid}/preview", headers=good).status_code == 200


def test_audit_and_bad_status(client, proposer):
    proposer.propose(set_value("a", 10), "a")
    assert client.get("/api/audit").json()[0]["event"] == "proposed"
    assert client.get("/api/proposals?status=nonsense").status_code == 400
    assert client.get("/api/proposals/999").status_code == 404
