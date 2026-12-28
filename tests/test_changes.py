import asyncio
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import json
import time
from uuid import uuid4

import pytest
from sqlalchemy import func, select

from backend import change_api
from backend.accounts import Audit
from backend.change_models import Change, Execution, Attempt, FollowUp, ResourceGuard
from backend.cluster import Cluster, Workload, inventory
from backend.cluster_write import MARK
from backend.executor import Executor
from backend.worker import build_tools
from backend.toolbox import ToolError
from platform_helpers import P, ROOT, STOCK, disposable, send, chat
from change_helpers import BASE, POLICY, approved, draft, key, ok, preview, rule, submit, trial, vote, FakeWriter


@pytest.fixture
def lab(tmp_path,monkeypatch):
    path=tmp_path/"inventory.json"
    data=dict(project="orders",id="order-test",namespace="ia-trial-order",deployment="order-api",
              aliases=["订单服务"],environment="test",api="https://127.0.0.1:1",cluster="trial",
              reader="fixture",ca="fixture",writable=True)
    path.write_text(json.dumps([data]))
    monkeypatch.setenv("IA_TARGETS_FILE",str(path))
    fake=FakeWriter(inventory("orders")[0])
    async def observe(self):
        return await fake.observe()
    monkeypatch.setattr(Cluster,"observe",observe)
    with disposable(tmp_path) as cfg, trial(cfg) as ctx:
        ctx.fake,ctx.path,ctx.data=fake,path,data
        ctx.execs=[Executor(ctx.store,name,writer=lambda p,t:fake) for name in ("exe-a","exe-b")]
        yield ctx


def test_diagnosis_only_preview_and_mismatches(lab):
    a=lab.a
    assert not ok(a.get(BASE))["items"]
    status=ok(a.get(P+"/targets/order-test/status"))
    assert status["ready"]==2 and len(status["pods"])==2 and "_deployment" not in status
    for text,desired,allowed in [("订单服务为什么重启",None,False),("订单服务扩容到 3 可以吗",3,False),
                   ("请申请将订单服务扩容到 3",4,False),("请申请将订单服务扩容到 3",3,True)]:
        rid=ok(send(a,lab.sid,text))["run_id"]
        job=lab.dispatcher.claim("read-only")
        box=build_tools(lab.store,job)
        box.plan(rid,text)
        args={"target":"order-test","action":"scale" if desired else "restart","replicas":desired}
        call=box.invoke(rid,"change_preview",args)
        if allowed:
            result=asyncio.run(call)
            assert result["preview"]["after"]==3
        else:
            with pytest.raises(ToolError):
                asyncio.run(call)
        lab.dispatcher.finish(job,"done")
    assert not ok(a.get(BASE))["items"] and not lab.fake.calls
    assert lab.b.get(BASE+"/previews/"+result["preview"]["id"]).status_code==404


def test_prefill_is_scoped_to_current_user_and_never_submits(lab):
    text="查值班手册和 order-test 当前就绪情况，准备把 order-test 扩容到 3 个副本的变更预览。"
    rid=ok(send(lab.a,lab.sid,text))["run_id"]
    job=lab.dispatcher.claim("read-only")
    box=build_tools(lab.store,job)
    hint=box.plan(rid,text)
    assert "change_preview" in hint and "knowledge_search" in hint
    lab.dispatcher.finish(job,"done")
    suffix="/targets?run_id="+rid
    assert ok(lab.a.get(P+suffix))["suggestion"]==dict(target="order-test",action="scale",replicas=3)
    assert lab.b.get(P+suffix).status_code==404
    assert lab.a.get(STOCK+suffix).status_code==404
    from backend.changes import suggestion
    for query in ("请不要申请 order-test 扩容到 3", "申请 order-test-2 扩容到 4",
                  "如何申请订单服务重启", "请申请订单服务扩容到 3 或 4",
                  "请申请订单服务扩容到 3.5", "申请订单服务重启并扩容到 3"):
        assert suggestion(query,inventory("orders")) is None
    assert not ok(lab.a.get(BASE))["items"] and not lab.fake.calls


def test_simulator_deny_conflict_self_and_distinct_people(lab):
    def simulate(rules, *, restart=False):
        policy=dict(rules=rules,version=1)
        return ok(lab.a.post(POLICY+"/simulate",json=dict(applicant=lab.owner,target="order-test",
            action="restart" if restart else "scale",replicas=None if restart else 3,before=2,policy=policy)))
    legal=rule("up",[[lab.duty],[lab.lead]])
    assert simulate([legal])["allowed"]
    for rules in [[],[dict(legal,enabled=False)],[legal,legal],[legal,rule("up",mode="deny",priority=0)],
                  [rule("up",[[lab.duty],[lab.duty]])],[rule("up",[[lab.owner]])]]:
        assert not simulate(rules)["allowed"]
    own=rule("restart",mode="self")
    assert not simulate([own],restart=True)["allowed"]
    lab.path.write_text(json.dumps([dict(lab.data,namespace="ia-sandbox-order",owner=lab.owner)]))
    assert simulate([own],restart=True)["allowed"]
    assert not simulate([rule("up",mode="self")])["allowed"]
    assert lab.b.put(POLICY,json=lab.policy).status_code==403


def test_draft_idempotence_freeze_edit_stale_roles_and_expiry(lab):
    a,b,c=lab.a,lab.b,lab.c
    item=draft(lab)
    route=BASE+"/"+item["id"]
    assert b.get(route).status_code==404 and not ok(b.get(BASE))["items"]
    again=ok(a.post(BASE,headers=key(),json={"preview_id":item["preview"]["id"]}))
    assert item["id"]==again["id"]
    old=submit(lab,item)
    assert vote(a,old).status_code==403
    assert vote(c,old).status_code in (403,404)
    assert b.post(route+"/withdraw",json={"revision":1}).status_code==404
    assert "run_id" not in ok(b.get(route))["preview"]
    edited=ok(a.patch(route,headers=key(),json={"revision":1,"preview_id":preview(lab,4)["id"]}))
    assert edited["revision"]==2 and vote(b,old).status_code==404
    item=submit(lab,edited)
    assert vote(b,old).status_code==409
    assert ok(a.put(POLICY,json=lab.policy))["version"]==2
    assert vote(b,item).status_code==409
    assert ok(a.get(route))["status"]=="stale"
    assert ok(a.get(P+"/sessions/"+lab.sid))["runs"][0]["changes"][0]["status"]=="stale"
    item=submit(lab,draft(lab))
    with lab.store.tx() as db:
        db.get(Change,item["id"]).expires=time.time()-1
    assert vote(b,item).status_code==409
    item=submit(lab,draft(lab))
    assert ok(a.put(P+"/members/"+lab.duty,json={"roles":["member"],"version":1}))["version"]==2
    assert vote(b,item).status_code==404
    assert not lab.execs[0].claim()
    assert not lab.fake.calls


def test_one_executor_one_intent_one_followup_and_scale(lab):
    primary,second=lab.execs
    # Keep the length and layout of two Pod/process identities, with test-only values.
    primary.name = "ia-executor-testworker-00001/000000000001"
    second.name = "ia-executor-testworker-00002/000000000002"
    item=approved(lab,None)
    with ThreadPoolExecutor(2) as pool:
        jobs=list(pool.map(lambda worker:worker.claim(),lab.execs))
    assert sum(bool(j) for j in jobs)==1
    job=next(j for j in jobs if j)
    assert lab.a.post(BASE+"/"+item["id"]+"/withdraw",json={"revision":1}).status_code==409
    asyncio.run(primary.submit(job))
    asyncio.run(second.submit(job))
    assert len(lab.fake.calls)==1
    assert asyncio.run(second.observe(job))=="verified"
    assert not second.claim()
    after=ok(lab.a.get(BASE+"/"+item["id"]))
    assert after["execution"]["accepted_at"] and after["status"]=="verified"
    item=approved(lab,3,follow=True)
    job=primary.claim()
    asyncio.run(primary.submit(job))
    assert asyncio.run(primary.observe(job))=="verified"
    assert not second.take_observation(now_id=job.execution)
    with lab.store.tx(False) as db:
        assert db.scalar(select(func.count(FollowUp.run_id)))==1
        assert db.scalar(select(func.count(Attempt.execution)))==2
        follow_event = db.scalar(select(Audit).where(Audit.kind == "follow_up_created"))
        assert follow_event.actor == "change-executor" and follow_event.info["worker_id"] == primary.name
        claims = list(db.scalars(select(Audit).where(Audit.kind == "execution_claimed")))
        assert len(claims) == 2
        for row in claims:
            assert row.actor == "change-executor"
            assert row.info["worker_id"] == db.get(Execution, row.info["execution_id"]).owner
    follow=lab.dispatcher.claim("follow-worker")
    assert follow and follow.text.startswith("复查")
    lab.dispatcher.finish(follow,"done")
    item=submit(lab,draft(lab,2))
    assert vote(lab.c,item,level=2).status_code==409
    same=key()
    assert ok(vote(lab.b,item,head=same))["status"]=="pending"
    assert ok(vote(lab.b,item,head=same))["level"]==2
    assert vote(lab.b,item,level=2).status_code==403
    assert ok(vote(lab.c,item,level=2))["status"]=="approved"
    job=second.claim()
    asyncio.run(second.submit(job))
    assert asyncio.run(primary.observe(job))=="verified"
    assert [v[1] for v in lab.fake.calls]==[None,3,2]


def test_no_writes_for_stale_or_unsafe_target(lab):
    a=lab.a
    for keyname,bad in [("uid","replacement"),("replicas",4),("autoscaling",True),("quotas",None)]:
        approved(lab)
        worker=lab.execs[0]
        ticket=worker.claim()
        old=lab.fake.row[keyname]
        lab.fake.row[keyname]=bad
        asyncio.run(worker.submit(ticket))
        lab.fake.row[keyname]=old
        assert ok(a.get(BASE+"/"+ticket.change))["status"]=="stale"
    assert not lab.fake.calls
    assert a.post(BASE+"/previews",json=dict(run_id=lab.rid,target="order-test",action="scale",replicas=9)).status_code==409
    assert a.put(P+"/targets/order-test",json=dict(version=0,actions=["scale"],minimum=1,maximum=8)).status_code==422
    with pytest.raises(ValueError):
        Workload.model_validate(dict(lab.data,namespace="production"))


def test_decline_and_withdraw_no_dispatch(lab):
    item=submit(lab,draft(lab))
    assert ok(vote(lab.b,item,decision="reject"))["status"]=="rejected"
    item=approved(lab)
    assert ok(lab.a.post(BASE+"/"+item["id"]+"/withdraw",json={"revision":1}))["status"]=="withdrawn"
    assert not lab.execs[0].claim() and not lab.fake.calls


def test_missing_restart_receipt_can_be_proven_but_scale_is_ambiguous(lab):
    worker,other=lab.execs
    lab.fake.lose=True
    for desired in (None,3):
        item=approved(lab,desired)
        job=worker.claim()
        asyncio.run(worker.submit(job))
        ex=ok(lab.a.get(P+"/executions/"+job.execution))
        assert ex["status"]=="uncertain" and not ex["receipt"]
        assert ok(lab.a.post(P+"/executions/"+job.execution+"/reconcile"))["mode"]=="observe"
        obs=other.take_observation(now_id=job.execution)
        assert asyncio.run(other.observe(obs))==("verified" if desired is None else "uncertain")
        assert not worker.claim()
    assert len(lab.fake.calls)==2
    assert "归属待核查" in ok(lab.a.get(BASE+"/"+item["id"]))["reason"]
    approved(lab,2)
    assert not worker.claim() and len(lab.fake.calls)==2


def test_new_replicas_do_not_become_ready(lab):
    item=approved(lab,follow=True)
    ex=lab.execs[0]
    ticket=ex.claim()
    asyncio.run(ex.submit(ticket))
    lab.fake.row["ready"]=1
    with lab.store.tx() as db:
        db.get(Execution,ticket.execution).deadline=time.time()-1
    assert asyncio.run(ex.observe(ticket))=="failed"
    change=ok(lab.a.get(BASE+"/"+item["id"]))
    assert change["execution"]["accepted_at"] and not change["execution"]["follow_up_run_id"]


def test_withdraw_and_take_are_mutually_exclusive(lab):
    from threading import Barrier
    item=approved(lab)
    gate=Barrier(2,timeout=6)
    def withdraw():
        gate.wait()
        return lab.a.post(BASE+"/"+item["id"]+"/withdraw",json={"revision":1})
    def claim():
        gate.wait()
        return lab.execs[0].claim()
    with ThreadPoolExecutor(2) as pool:
        cancel_future, ticket_future=pool.submit(withdraw),pool.submit(claim)
        cancel, ticket=cancel_future.result(), ticket_future.result()
    assert cancel.is_success != bool(ticket)
    if ticket:
        assert cancel.status_code==409
        ok(lab.a.put(POLICY,json=lab.policy))
        asyncio.run(lab.execs[0].submit(ticket))
        assert ok(lab.a.get(BASE+"/"+item["id"]))["status"]=="stale"
    else:
        assert cancel.json()["status"]=="withdrawn"
    assert not lab.fake.calls


def test_revalidate_after_claim_and_keep_other_projects_separate(lab):
    item=approved(lab)
    worker=lab.execs[0]
    ticket=worker.claim()
    ok(lab.a.post(ROOT+"/projects",json={"id":"stock","name":"库存"}))
    assert lab.a.get(STOCK+"/changes/"+item["id"]).status_code==404
    assert lab.a.get(STOCK+"/executions/"+ticket.execution).status_code==404
    ok(lab.a.put(P+"/members/"+lab.duty,json={"roles":["member"],"version":1}))
    asyncio.run(worker.submit(ticket))
    assert not lab.fake.calls
    assert ok(lab.a.get(BASE+"/"+item["id"]))["status"]=="stale"
    snap=ok(lab.a.get(P+"/sessions/"+lab.sid))
    assert snap["runs"][0]["changes"][0]["id"]==item["id"]
