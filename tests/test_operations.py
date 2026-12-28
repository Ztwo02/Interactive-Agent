"""Drain a real SQL-owned chat at the end of one host, then inspect project aggregates."""
import asyncio
import os
import signal
from uuid import uuid4

import aiohttp
import pytest

from backend import lifecycle, worker
from backend.diagnostics import distribution
from backend.dispatch import Dispatcher
from backend.models import ModelAttempt, Run
from platform_helpers import P, disposable, seed, chat, user, send, session
from test_capabilities import server


def test_rolling_worker_waits_for_current_host(tmp_path, monkeypatch):
    async def run(api, store):
        stop=asyncio.Event()
        started=asyncio.Event()
        release=asyncio.Event()
        consumed=[]
        async def fake(dispatch,job,mailbox):
            consumed.append(job.rid)
            dispatch.emit(job,job.rid,"ready",{})
            started.set()
            await release.wait()
            dispatch.emit(job,job.rid,"delta",{"text":"private response"})
            dispatch.finish(job,"done")
        monkeypatch.setattr(worker,"execute",fake)
        sid=chat(api)
        a=send(api,sid,"secret question").json()["run_id"]
        b=send(api,sid,"more secrets").json()["run_id"]
        task=asyncio.create_task(worker.serve(store,stop))
        await asyncio.wait_for(started.wait(),3)
        stop.set()
        before=api.get(P+"/diagnostics").json()
        assert before["running_chats"]==before["queued"]["count"]==1
        release.set()
        await asyncio.wait_for(task,3)
        assert consumed==[a]
        report=api.get(P+"/diagnostics")
        assert "secret" not in report.text and a not in report.text and sid not in report.text
        assert report.json()["recent"]["first_delta"]["samples"]==1
        assert report.json()["pending"]["count"]==1
        assert report.json()["queued"]=={"count":0,"oldest_seconds":None}
        with store.tx(False) as db:
            assert db.get(Run,a).status=="done"
            assert db.get(Run,b).status=="pending"
        assert Dispatcher(store).claim("replacement").rid==b
    with disposable(tmp_path) as cfg:
        _,password=seed(cfg)
        with session(cfg,("owner",password)) as api:
            _,pw=user(api)
            for endpoint in ("/livez","/startupz","/readyz","/api/health"):
                assert api.get(endpoint).is_success
            asyncio.run(run(api,api.app.state.store))
        with session(cfg,("lin",pw)) as member:
            assert member.get(P+"/diagnostics").status_code==403
        with session(cfg) as visitor:
            assert visitor.get(P+"/diagnostics").status_code==401


def test_measurements():
    assert distribution([])=={"samples":0,"median_ms":None,"p95_ms":None}
    assert distribution([1,2,4,5])=={"samples":4,"median_ms":3,"p95_ms":5}
    assert distribution(range(1,101))["p95_ms"]==95


def test_historical_unknown_is_not_lost_behind_newer_confirmations(tmp_path):
    with disposable(tmp_path) as cfg:
        _,password=seed(cfg)
        with session(cfg,("owner",password)) as api:
            with api.app.state.store.tx() as db:
                for i in range(205):
                    db.add(ModelAttempt(id=str(uuid4()),project="orders",day="2026-12-20",created=100+i,
                        kind="embedding",job_id="sample",model="internal",reserve=10,
                        metering="confirmed" if i else "unknown",input_tokens=5 if i else None))
            data=api.get(P+"/usage?scope=project").json()
            assert data["totals"]["embedding"]==dict(input_tokens=1020,output_tokens=0,cached_tokens=0,
                                                      attempts=205,unknown=1,reserved=10)
            assert len(data["items"])==1 and data["items"][0]["metering"]=="unknown"
            assert not api.get(P+"/usage").json()["items"]


@pytest.mark.skipif(os.getenv("IA_PI_TESTS")!="1", reason="opt-in local sockets")
def test_draining_rejects_readiness_but_not_liveness(tmp_path):
    async def run(store):
        stop=asyncio.Event()
        async with server(lifecycle.health_app(store,stop),"") as url:
            async with aiohttp.ClientSession() as client:
                async def check(path,code):
                    async with client.get(url+path) as response:
                        assert response.status==code
                await check("/readyz",200)
                stop.set()
                await check("/readyz",503)
                await check("/livez",200)
    with disposable(tmp_path) as cfg:
        _,password=seed(cfg)
        with session(cfg,("owner",password)) as api:
            asyncio.run(run(api.app.state.store))


def test_no_new_claim_after_shutdown_signal(tmp_path,monkeypatch):
    loop=asyncio.new_event_loop()
    handlers={}
    monkeypatch.setattr(loop,"add_signal_handler",lambda s,fn:handlers.update({s:fn}))
    monkeypatch.setattr(loop,"remove_signal_handler",handlers.pop)
    monkeypatch.delenv("IA_PROBE_PORT",raising=False)
    done=[]
    async def work(stop):
        handlers[signal.SIGTERM]()
        await stop.wait()
        await asyncio.sleep(0)
        done.append(True)
    try:
        loop.run_until_complete(lifecycle.supervise(None,work))
    finally:
        loop.close()
    assert done==[True] and not handlers
