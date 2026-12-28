"""HTTP integration tests against the embedded worker and a fresh local database."""
import time
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from backend.config import Settings
from backend.main import create_app


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setenv("IA_DEMO_SECONDS", "1.3")
    config = Settings(database=f"sqlite:///{tmp_path / 'api.db'}", mode="demo",
                      worker="worker-a", access_token=uuid4().hex, embedded=True)
    with TestClient(create_app(config)) as client:
        client.headers["Authorization"] = f"Bearer {config.access_token}"
        yield client


def new_chat(api):
    response = api.post("/api/sessions", json={})
    assert response.status_code == 201
    return "/api/sessions/" + response.json()["id"]


def submit(api, path, text, *, key=None, **extra):
    route = "/guidance" if "target_run_id" in extra else "/messages"
    response = api.post(path + route, json={"text": text, **extra},
                        headers={"Idempotency-Key": key or uuid4().hex})
    assert response.status_code == 202, response.text
    return response.json()["run_id"]


def wait_for(api, path, condition, timeout=12):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        state = api.get(path).json()
        if condition(state):
            return state
        time.sleep(.04)
    pytest.fail(f"Timeout waiting for conversation state: {state}")


def test_access_and_validation(api):
    assert api.get("/api/health").status_code == 200
    assert api.get("/api/config").json()["mode"] == "demo"
    assert api.get("/api/sessions", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert api.post("/api/sessions", headers={"Origin": "https://other.invalid"}).status_code == 403
    path = new_chat(api)
    assert api.post(path + "/messages", json={"text": "no key"}).status_code == 422
    headers = {"Idempotency-Key": "request"}
    for body in ({"text": " "}, {"text": "x" * 16001}, {"text": "x", "worker": "worker-b"}):
        assert api.post(path + "/messages", json=body, headers=headers).status_code == 422
    target = {"target_run_id": str(uuid4())}
    for bad in ({"priority": "later", "text": "x"}, {"run_id": str(uuid4())},
                {"text": "both", "run_id": str(uuid4()), "version": 1}):
        assert api.post(path + "/guidance", json={**target, **bad}, headers=headers).status_code == 422
    assert api.get(path).json()["runs"] == []


def test_retry_and_session_isolation(api):
    first, second = new_chat(api), new_chat(api)
    rid = submit(api, first, "first", key="same")
    assert submit(api, first, "first", key="same") == rid
    changed = api.post(first + "/messages", headers={"Idempotency-Key": "same"}, json={"text": "changed"})
    assert changed.status_code == 409
    assert len(api.get(first).json()["runs"]) == 1
    assert api.get(second + "/events", params={"run_id": rid}).status_code == 404
    assert api.get(second + "/queue/" + rid).status_code == 404
    guide = api.post(second + "/guidance", headers={"Idempotency-Key": "foreign"},
                     json={"target_run_id": rid, "text": "foreign"})
    assert guide.status_code == 409
    assert api.post(second + "/stop", json={"run_id": rid}).status_code == 409
    assert api.get(second).json()["runs"] == []


def test_guidance_outputs_keep_the_right_run(api):
    path = new_chat(api)
    host = submit(api, path, "plan")
    wait_for(api, path, lambda s: s["runs"][0]["can_guide"])
    now = submit(api, path, "室内", target_run_id=host, priority="now", key="guide")
    assert submit(api, path, "室内", target_run_id=host, priority="now", key="guide") == now
    later = submit(api, path, "cost", target_run_id=host, priority="next")
    assert len({host, now, later}) == 3
    state = wait_for(api, path, lambda s: not s["active_run_id"])
    assert not state["paused"]
    runs = {r["id"]: r for r in state["runs"]}
    assert runs[host]["continued_by"] == now
    for rid in (host, now, later):
        row = runs[rid]
        assert row["host_run_id"] == host and row["worker_id"] == "worker-a"
        assert row["status"] == "done"
        events = api.get(path + "/events", params={"run_id": rid}).json()["items"]
        assert all(e["run_id"] == rid and e["host_run_id"] == host for e in events)
        assert "".join(e["data"]["text"] for e in events if e["kind"] == "delta") == row["answer"]
        if rid != host:
            assert [e["kind"] for e in events if e["kind"] in ("written", "echo")] == ["written", "echo"]
    records = api.get(path + "/events").json()["items"]
    assert [e["run_id"] for e in records if e["kind"] == "result"] == [host, now, later]
    assert [e["run_id"] for e in records if e["kind"] == "claimed"] == [host]
    after = records[-3]["id"]
    assert api.get(path + "/events", params={"after": after}).json()["items"] == records[-2:]


def test_queue_crud_and_single_handoff_after_stop(api):
    path = new_chat(api)
    host = submit(api, path, "current")
    wait_for(api, path, lambda s: s["runs"][0]["can_guide"])
    a, b = (submit(api, path, text) for text in ("a", "b"))
    queue = path + "/queue"
    pending = api.get(queue).json()
    assert [r["id"] for r in pending["items"]] == [a, b]
    version = pending["version"]
    edited = api.patch(f"{queue}/{a}", json={"version": version, "text": "a2"})
    assert edited.status_code == 200
    assert api.get(f"{queue}/{a}").json()["text"] == "a2"
    assert api.delete(f"{queue}/{a}", params={"version": version}).status_code == 409
    ordered = api.post(queue + "/reorder", json={"version": edited.json()["version"], "run_ids": [b, a]})
    assert ordered.status_code == 200
    assert api.get(path).json()["queue"] == [b, a]
    assert api.delete(f"{queue}/{b}", params={"version": ordered.json()["version"]}).status_code == 200
    assert api.post(path + "/stop", json={"run_id": host}).status_code == 200
    state = wait_for(api, path, lambda s: not s["active_run_id"])
    assert not state["queue"]
    assert {r["id"]: r["status"] for r in state["runs"]} == {
        host: "cancelled", a: "done", b: "cancelled"
    }
    events = api.get(path + "/events").json()["items"]
    assert [e["run_id"] for e in events if e["kind"] == "promoted"] == [a]
    assert [e["run_id"] for e in events if e["kind"] == "claimed"] == [host, a]


def test_offline_follow_up_restores_history_and_keeps_sessions_separate(api, monkeypatch):
    monkeypatch.setenv("IA_DEMO_SECONDS", "0")
    path = new_chat(api)
    sales = "上周 1000 人访问、200 人加购、80 人下单。本周 1200 人访问、216 人加购、108 人下单。"
    submit(api, path, sales)
    first = wait_for(api, path, lambda state: not state["active_run_id"])
    assert "50.0%" in first["runs"][0]["answer"]
    rid = submit(api, path, "改成晨会简报")
    state = wait_for(api, path, lambda state: not state["active_run_id"])
    summary = state["runs"][-1]
    assert summary["id"] == rid and "50.0%" in summary["answer"]
    assert summary["input_tokens"] is None and summary["output_tokens"] is None
    events = api.get(path + "/events", params={"after": first["cursor"]}).json()["items"]
    assert [e["run_id"] for e in events if e["kind"] == "result"] == [rid]
    other = new_chat(api)
    submit(api, other, "改成晨会简报")
    reply = wait_for(api, other, lambda state: not state["active_run_id"])["runs"][0]["answer"]
    assert "请先" in reply and "50.0%" not in reply
