"""A console can inspect activity without acquiring a lease or exposing messages."""
import json
from types import SimpleNamespace as Record
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from aiokafka import TopicPartition

from backend.config import Settings
from backend.inspector import event_metadata, kafka_window, redis_info
from backend.main import create_app
from backend.transport import Mailbox
from deploy.pod_snapshot import selected_pod, save


@pytest.fixture
def workspace(tmp_path):
    cfg = Settings(database=f"sqlite:///{tmp_path / 'store.db'}", embedded=False,
                   access_token=uuid4().hex, pods_file=str(tmp_path / "pods.json"))
    app = create_app(cfg)
    with TestClient(app) as client:
        client.headers["Authorization"] = "Bearer " + cfg.access_token
        yield app.state, client, tmp_path


def test_diagnostics_read_only_and_scoped(workspace):
    state, client, _ = workspace
    a = state.store.create("first")["id"]
    b = state.store.create("second")["id"]
    for sid in [a, b]:
        state.store.submit(sid, "client-input", {"text": "not for diagnostics"})
    before = state.store.snapshot(a)
    route = "/api/sessions/" + a + "/inspect/"
    assert client.get(route + "sql", headers={"Authorization": "bad"}).status_code == 401
    assert client.get(route + "sql", headers={"Origin": "https://other.invalid"}).status_code == 403
    assert client.get(route.replace(a, str(uuid4())) + "sql").status_code == 404
    assert client.get(route + "bad").status_code == 422
    assert client.post(route + "sql").status_code == 405
    data = client.get(route + "sql").json()
    assert data["session"]["id"] == a
    assert b not in str(data) and "not for diagnostics" not in str(data)
    assert len(data["runs"]) == len(data["events"]) == 1
    assert data["runs"][0]["run_id"] == data["events"][0]["run_id"] == before["active_run_id"]
    for view in ("redis", "kafka"):
        assert client.get(route + view).json()[view] is None
    # Missing or invalid snapshots report unavailability without internal details.
    response = client.get(route + "pods")
    assert response.status_code == 503 and "pods.json" not in response.text
    assert state.store.snapshot(a) == before


def test_pod_projection_has_no_container_config(workspace):
    state, client, tmp = workspace
    sid = state.store.create("first")["id"]
    item = {"metadata": {"name": "runner", "namespace": "ia", "annotations": {"private": "secret"}},
            "spec": {"nodeName": "host", "containers": [{"env": [{"value": "secret"}]}]},
            "status": {"phase": "Running", "conditions": [{"type": "Ready", "status": "True"}],
                       "containerStatuses": [{"restartCount": 2}]}}
    row = selected_pod("a", item)
    assert "secret" not in str(row)
    save(tmp / "pods.json", {"sampled_at": 100, "pods": [{**row, "extra": "secret"}]})
    result = client.get(f"/api/sessions/{sid}/inspect/pods")
    assert result.status_code == 200 and "secret" not in result.text
    assert result.json()["pods"]["items"] == [row]
    assert row["ready"] and row["restarts"] == 2


@pytest.mark.asyncio
async def test_redis_keeps_successful_receipt_when_list_drained():
    box = Mailbox(Settings(database="sqlite://"))
    box.client = MagicMock()
    pipe = MagicMock()
    box.client.pipeline.return_value.__aenter__.return_value = pipe
    pipe.rpush.return_value = pipe.ltrim.return_value = pipe.expire.return_value = pipe
    pipe.execute = AsyncMock(side_effect=[[1, True, True], [1, True, True], [0, -2, 0, -2]])
    box.client.info = AsyncMock(return_value={"cmdstat_rpush": {"calls": 2}})
    await box.signal("worker/1", "ours")
    await box.signal("worker/2", "other")
    info = await redis_info(box, [{"run_id": "ours", "worker_id": "worker/1"}])
    assert [k["pending"] for k in info["keys"]] == [True, False]
    assert info["keys"][1]["ttl"] == -2
    assert info["commands"][0]["calls"] == 2
    assert info["receipts"][0]["run_id"] == "ours" and "other" not in str(info)


def packet(seq, offset=0, sid="s"):
    message = {"session_id": sid, "run_id": "r", "host_run_id": "r", "kind": "delta",
               "event_id": f"{sid}:{seq}", "id": seq, "data": {"text": "secret"}}
    return Record(value=json.dumps(message).encode(), key=b"r", partition=2, offset=offset, timestamp=1000)


@pytest.mark.asyncio
async def test_kafka_is_bounded_and_never_commits():
    a, b = TopicPartition("events", 2), TopicPartition("events", 3)
    consumer = MagicMock()
    consumer.assignment.return_value = {a, b}
    consumer.beginning_offsets = AsyncMock(return_value={a: 8, b: 5})
    consumer.end_offsets = AsyncMock(return_value={a: 550, b: 5})
    consumer.getmany = AsyncMock(return_value={
        a: [packet(3, 38), packet(5, 39, "unrelated"), packet(1, 549), packet(4, 550)]})
    data = await kafka_window(consumer, "s", {"r"})
    consumer.seek.assert_called_once_with(a, 38)
    consumer.commit.assert_not_called()
    assert all(row["complete"] for row in data["partitions"])
    assert [row["seq"] for row in data["messages"]] == [3, 1]
    assert "secret" not in str(data) and "unrelated" not in str(data)
    consumer.getmany = AsyncMock(side_effect=[{}, {a: []}, {a: [packet(3, 549)]}])
    late = await kafka_window(consumer, "s", {"r"})
    assert all(row["complete"] for row in late["partitions"])
    assert [m["seq"] for m in late["messages"]] == [3]
    consumer.getmany = AsyncMock(return_value={})
    assert not (await kafka_window(consumer, "s", {"r"}))["partitions"][0]["complete"]
    assert consumer.getmany.await_count == 4


def test_kafka_unrelated_records_and_invalid_json():
    for sample in [b"bad", b"null", b"[]", b"{}", b'{"id":true}', b"x" * 1048577]:
        assert event_metadata(Record(value=sample), "s", {"r"}) is None
    assert event_metadata(packet(1), "s", {"other"}) is None
    assert event_metadata(packet(1), "other", {"r"}) is None


def test_kafka_session_scoped_event_uses_session_key():
    row = packet(1)
    msg = dict(json.loads(row.value), kind="reordered", run_id=None, host_run_id=None)
    row.value = json.dumps(msg).encode()
    row.key = b"s"
    result = event_metadata(row, "s", {"r"})
    assert result["run_id"] is None and result["key_matches"]
    assert event_metadata(row, "another", {"r"}) is None
