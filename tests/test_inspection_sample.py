from dataclasses import replace
from unittest.mock import AsyncMock
import json
import time

import pytest

from backend.inspection_sample import read_sample, MAX_BYTES
from backend.inspector import kafka_info, pods
from platform_helpers import P, chat, seed, session, settings, user


@pytest.fixture
def sample(tmp_path):
    file = tmp_path/"sample.json"
    cfg = replace(settings(tmp_path), inspection_file=str(file), workspace="lab", topic="audit")
    data = {"events":[dict(seq=1,run_id="r",host_run_id="r",kind="done")],
            "runs":[dict(worker_id="pod/1")]}
    msg = dict(seq=1,run_id="r",host_run_id="r",kind="done",partition=0,offset=10,
               key_scope="session",key_matches=True,timestamp_ms=123,extra="not-public")
    doc = dict(version=1,project="orders",workspace="lab",session_id="s",
               redis=dict(sampled_at=time.time(),keys=[
                 dict(key="ia:lab:pending",length=0,ttl=-2),
                 dict(key="ia:lab:orders:inbox:pod/1",length=1,ttl=3),
                 dict(key="ia:lab:other:inbox:pod/1",length=2,ttl=9)]),
               kafka=dict(sampled_at=time.time(),topic="audit",partitions=[
                 dict(beginning=0,start=2,end=13,partition=0,complete=True)],
                 messages=[msg,dict(msg,kind="other"),dict(msg,run_id="other"),dict(msg,offset=13)]))
    def read(view="kafka"):
        file.write_text(json.dumps(doc))
        return read_sample(cfg,"orders","s",data,view)
    return cfg,doc,read


def test_filter_and_never_return_payload(sample):
    _,_,read = sample
    data = read()
    assert len(data["messages"]) == 1 and data["messages"][0]["key_matches"]
    assert data["messages"][0]["key_scope"] == "session"
    assert "not-public" not in str(data)
    keys = read("redis")["keys"]
    assert len(keys)==2 and keys[0]["pending"] and not keys[1]["pending"]
    assert "other" not in str(keys)


def test_empty_optional_volume_has_no_observation(sample, tmp_path):
    cfg, _, _ = sample
    assert pods(tmp_path / "pods.json", optional=True) is None
    with pytest.raises(FileNotFoundError):
        pods(tmp_path / "pods.json")
    for view in ("kafka", "redis"):
        assert read_sample(cfg, "orders", "s", {}, view) is None


@pytest.mark.parametrize("field",["workspace","project","session_id","version"])
def test_unrelated_observation_never_visible(sample,field):
    _,doc,read = sample
    doc[field] = "other"
    assert read() is None and read("redis") is None


def test_wrong_topic_and_invalid_values(sample):
    _,doc,read = sample
    doc["kafka"]["topic"]="different"
    assert read() is None
    doc["redis"]["keys"][0]["length"]=False
    with pytest.raises(ValueError):
        read("redis")
    doc["kafka"]["topic"]="audit"
    doc["kafka"]["partitions"][0]["end"]=1
    with pytest.raises(ValueError):
        read()
    doc["kafka"]["sampled_at"]=float("nan")
    with pytest.raises(ValueError):
        read()
    doc["padding"]="a"*MAX_BYTES
    with pytest.raises(ValueError):
        read()


def test_isolated_admin_only_no_external_access(sample, monkeypatch):
    cfg,doc,read = sample
    _,root = seed(cfg)
    for name in ("redis_info","kafka_info"):
        monkeypatch.setattr("backend.inspector."+name,AsyncMock(side_effect=AssertionError("external access")))
    with session(cfg,("owner",root)) as admin:
        _,pwd = user(admin,roles=("member","admin"))
        _,regular = user(admin,"reviewer")
        with session(cfg,("lin",pwd)) as client, session(cfg,("reviewer",regular)) as member:
            sid = chat(client)
            other = chat(member)
            for name in ("redis","kafka"):
                route=P+f"/sessions/{sid}/inspect/{name}"
                assert member.get(route).status_code==404
                assert member.get(P+f"/sessions/{other}/inspect/{name}").status_code==403
                res=client.get(route)
                assert res.status_code==200 and res.json()[name] is None
                doc["session_id"]=sid
                read("redis")
                res=client.get(route)
                assert res.json()["external_sample"] and res.json()[name] is not None
                doc["session_id"]="s"
                read("redis")


@pytest.mark.asyncio
async def test_broker_verification_options_forwarded(sample,monkeypatch):
    cfg,*_ = sample
    opts={"security_protocol":"SSL","ssl_context":object()}
    monkeypatch.setattr("backend.inspector.broker_options",lambda:opts)
    consumer=AsyncMock()
    seen={}
    def client(*args,**kw):
        seen.update(kw)
        return consumer
    monkeypatch.setattr("aiokafka.AIOKafkaConsumer",client)
    monkeypatch.setattr("backend.inspector.kafka_window",AsyncMock(return_value=dict(partitions=[],messages=[])))
    await kafka_info(replace(cfg,kafka="recorder"),"s",[])
    assert seen["ssl_context"] is opts["ssl_context"] and seen["security_protocol"]=="SSL"
    assert seen["group_id"] is None and not seen["enable_auto_commit"]
    consumer.commit.assert_not_called()
    consumer.stop.assert_awaited_once()
