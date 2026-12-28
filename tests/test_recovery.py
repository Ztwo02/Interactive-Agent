"""Recover real project data without resuming authorities, sessions or external writes."""
import asyncio
from dataclasses import replace
import json
from datetime import datetime
import time

import pytest
from sqlalchemy import func, select

from backend import recovery
from backend.accounts import Login
from backend.change_models import Change, Execution
from backend.dispatch import Dispatcher
from backend.executor import Executor
from backend.knowledge_models import Chunk
from backend.models import Run, ModelAttempt
from backend.store import Conflict, Store
from change_helpers import approved, draft, ok, submit
from platform_helpers import P, ROOT, disposable, seed, send, session, settings
from test_ingest import post, run, source, parts
from test_changes import lab


def target(tmp_path):
    directory=tmp_path/"isolated"
    directory.mkdir()
    return replace(settings(directory),restore=True)


def test_accepted_intent_stays_locked_rebuild_and_release(lab,tmp_path):
    api, worker = lab.a,lab.execs[0]
    run(api,post(api,"值班.md","# 交接\n只读核对订单状态。".encode()))
    ref=parts(api,source(api)["documents"][0])[0]["reference"]
    pending=submit(lab,draft(lab))
    done=approved(lab)
    ticket=worker.claim()
    asyncio.run(worker.submit(ticket))
    assert len(lab.fake.calls)==1
    now=ok(send(api,lab.sid,"测试未完成的输入"))["run_id"]
    job=lab.dispatcher.claim("pre-recovery")
    assert job.rid==now
    lab.dispatcher.emit(job,now,"model_started",
                        dict(attempt_id="held-attempt",step_id="inflight",tools=[],model="internal",reserve=100))
    queued=ok(send(api,lab.sid,"待处理，禁止自动重放"))["run_id"]
    root=tmp_path/"backup"
    meta=recovery.backup(lab.store,root)
    post_point=ok(send(api,lab.sid,"快照之后的一条"))["run_id"]
    failed=time.time()
    dest=target(tmp_path)
    store=Store(dest)
    started=time.monotonic()
    report=recovery.restore(store,root,expected=meta["manifest_sha256"])
    assert pending["id"] in report["stale_changes"]
    assert report["held_executions"]==[ticket.execution]
    assert report["paused_sessions"]==[lab.sid]
    assert report["unknown_usage"]==["held-attempt"]
    assert report["frozen"] and not report["index"]
    with store.tx(False) as db:
        assert db.get(Execution,ticket.execution).status=="uncertain"
        assert db.get(Change,done["id"]).status=="uncertain"
        assert db.get(Run,now).status=="unknown"
        assert db.get(Run,queued).status=="queued" and not db.get(Run,post_point)
        assert db.scalar(select(func.count()).select_from(Login))==0
    with pytest.raises(Conflict):
        store.create("不允许写入")
    assert Dispatcher(store).claim("no") is None
    with pytest.raises(RuntimeError):
        Executor(store,"worker")
    normal=Store(replace(dest,restore=False))
    with pytest.raises(RuntimeError,match="冻结"):
        normal.initialize()
    with pytest.raises(Conflict):
        normal.create("防止漏配")
    with pytest.raises(ValueError):
        recovery.release(store,expected=report["review_sha256"],ticket="REQ-7")
    with session(dest,("owner",lab.password)) as viewer:
        assert ok(viewer.get(P+"/citations/"+ref))["text"]=="只读核对订单状态。"
        assert viewer.post(P+"/sessions",json={"title":"write"}).status_code==403
        assert ok(viewer.post(ROOT+"/auth/logout"))["ok"]
    query_rto=time.monotonic()-started
    rebuilt=recovery.rebuild(store)
    assert rebuilt["rebuilt_chunks"]==1 and recovery.rebuild(store)==rebuilt
    listed=recovery.review(store)
    with pytest.raises(ValueError):
        recovery.release(store,expected=report["review_sha256"],ticket="REQ-8")
    with session(dest,("owner",lab.password)) as viewer:
        assert viewer.get(ROOT+"/me").is_success
    with store.tx(False) as db:
        assert db.scalar(select(func.count()).select_from(Login)) > 0
    assert recovery.release(store,expected=listed["review_sha256"],ticket="REQ-9")["held_executions"]
    with store.tx(False) as db:
        assert db.scalar(select(func.count()).select_from(Login))==0
    with pytest.raises(RuntimeError,match="已冻结"):
        store.initialize()
    with pytest.raises(Conflict):
        with store.tx(identity_only=True):
            pass
    normal.initialize()
    assert not Dispatcher(normal).claim("should-stay-paused")
    assert not Executor(normal,"observer").claim()
    with session(normal.cfg,("owner",lab.password)) as active:
        assert ok(active.post(P+"/sessions",json={"title":"恢复后可用"}))["id"]
    print(json.dumps(dict(source=lab.store.engine.dialect.name,target="sqlite",
        lost_inputs=1,loss_seconds=round(failed-datetime.fromisoformat(meta["snapshot"]).timestamp(),3),
        read_s=round(query_rto,3),write_s=round(time.monotonic()-started,3),**rebuilt)))
    normal.engine.dispose()
    store.engine.dispose()


def test_rebuild_does_not_reactivate_revocations_and_restore_must_be_empty(tmp_path):
    directory=tmp_path/"initial"
    directory.mkdir()
    cfg=settings(directory)
    _,password=seed(cfg)
    root=tmp_path/"backup"
    with session(cfg,("owner",password)) as client:
        for name in ("保留","撤权"):
            run(client,post(client,name+".md",("样本"+name).encode()))
        s=next(s for s in client.get(P+"/knowledge/sources").json()["items"] if s["name"]=="撤权.md")
        ref=parts(client,s["documents"][0])[0]["reference"]
        ok(client.patch(P+"/knowledge/sources/"+s["id"],json={"enabled":False,"version":s["version"]}))
        meta=recovery.backup(client.app.state.store,root)
    assert meta["originals"]==1
    with disposable(tmp_path) as replica:
        dest=replace(replica,restore=True)
        store=Store(dest)
        with pytest.raises(ValueError,match="摘要"):
            recovery.restore(store,root,expected="invalid")
        report=recovery.restore(store,root,expected=meta["manifest_sha256"])
        assert report["frozen"]
        with pytest.raises(ValueError,match="空库"):
            recovery.restore(store,root,expected=meta["manifest_sha256"])
        assert recovery.rebuild(store)["documents"]==1
        with session(dest,("owner",password)) as viewer:
            assert viewer.get(P+"/citations/"+ref).status_code==404
        with store.tx(False) as db:
            assert db.get(Chunk,ref).content==""
            assert db.scalar(select(func.count()).select_from(ModelAttempt))==0
        print("restore target",store.engine.dialect.name)
        store.engine.dispose()


def test_changed_archive_is_rejected_before_writing(tmp_path):
    cfg=settings(tmp_path)
    seed(cfg)
    db=Store(cfg)
    root=tmp_path/"backup"
    meta=recovery.backup(db,root)
    (root/"records.jsonl").write_text('["ia_users",{}]\n')
    blank=Store(target(tmp_path))
    with pytest.raises(ValueError,match="有变化"):
        recovery.restore(blank,root,expected=meta["manifest_sha256"])
    db.engine.dispose()
    blank.engine.dispose()
