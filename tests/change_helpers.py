"""The same HTTP clients drive unit tests and the optional real trial cluster exercise."""
from contextlib import ExitStack, contextmanager
from copy import deepcopy
from types import SimpleNamespace
from uuid import uuid4

from backend.cluster import inventory
from backend.cluster_write import MARK, validate_live, Unsafe, Uncertain
from backend.dispatch import Dispatcher
from backend.executor import Executor
from platform_helpers import P, chat, seed, send, session, user

BASE=P+"/changes"
POLICY=P+"/policies/default"


def key():
    return {"Idempotency-Key":str(uuid4())}


def ok(r):
    assert r.is_success, (r.status_code,r.text[:600])
    return r.json()


def rule(op,stages=None,mode="review",**more):
    return dict(name="审批 "+op,mode=mode,target="order-test",operation=op,stages=stages or [],**more)


@contextmanager
def trial(cfg):
    owner,pw=seed(cfg)
    with ExitStack() as stack:
        def login(name,password):
            return stack.enter_context(session(cfg,(name,password)))
        a=login("owner",pw)
        b_id,b_pw=user(a,"review-a",roles=["approver","member"])
        c_id,c_pw=user(a,"review-b",roles=["approver","member"])
        b,c=login("review-a",b_pw),login("review-b",c_pw)
        rules=[rule("up",[[b_id]]),rule("restart",[[b_id]]),rule("down",[[b_id],[c_id]])]
        policy=ok(a.put(POLICY,json={"version":0,"rules":rules}))
        sid=chat(a)
        rid=ok(send(a,sid,"请核对 order-test 的就绪情况"))["run_id"]
        d=Dispatcher(a.app.state.store)
        job=d.claim("diagnosis-worker")
        assert job.rid==rid
        d.emit(job,rid,"result",dict(is_error=False))
        d.finish(job,"done")
        yield SimpleNamespace(a=a,b=b,c=c,password=pw,owner=owner,duty=b_id,lead=c_id,policy=policy,sid=sid,rid=rid,
                              store=a.app.state.store,dispatcher=d)


def preview(lab,desired=3):
    return ok(lab.a.post(BASE+"/previews",json=dict(run_id=lab.rid,
        target="order-test",action="restart" if desired is None else "scale",replicas=desired)))


def draft(lab,desired=3,follow=False):
    p=preview(lab,desired)
    return ok(lab.a.post(BASE,json={"preview_id":p["id"],"follow":follow},headers=key()))


def submit(lab,item):
    return ok(lab.a.post(BASE+"/"+item["id"]+"/submit",
                     json={"revision":item["revision"]},headers=key()))


def vote(api,item,level=1,decision="approve",*,head=None):
    return api.post(BASE+"/"+item["id"]+"/decisions",
            json={"level":level,"decision":decision,"reason":"已核对测试目标及范围","revision":item["revision"]},
            headers=head or key())


def approved(lab,desired=3,follow=False):
    item=submit(lab,draft(lab,desired,follow))
    assert item["status"]=="pending",item
    item=ok(vote(lab.b,item))
    if item["status"]=="pending":
        item=ok(vote(lab.c,item,2))
    assert item["status"]=="approved",item
    return item


class FakeWriter:
    def __init__(self, target):
        self.t=target
        self.calls=[]
        self.healthy=True
        self.lose=False
        self.row=dict(target=target.id,resource=target.resource,uid=str(uuid4()),generation=1,
              resource_version="v1",observed=1,replicas=2,ready=2,available=2,updated=2,autoscaling=False,
              quotas=[],bounds=[2,5],pods=[],serving=2,events=[],sampled_at="2026-01-01T01:00:00Z",
              _deployment={"metadata":{},"spec":{"strategy":{"type":"RollingUpdate"},
                  "template":{"metadata":{"annotations":{MARK:"initial"}},
                              "spec":{"automountServiceAccountToken":False}}}})
        self.pods()

    def pods(self):
        self.row["pods"]=[dict(name=f"order-{n}",uid=str(uuid4()),ready=True,terminating=False,
                       restarts=0,recent_exits=[]) for n in range(self.row["replicas"])]

    async def health(self):
        return self.healthy

    async def observe(self):
        return deepcopy(self.row)

    async def preflight(self,sample,action,desired,eid):
        validate_live(self.t,sample,action,desired)
        if not self.healthy:
            raise Unsafe("健康检查未通过")

    async def apply(self,sample,action,desired,eid):
        self.calls.append((action,desired,eid))
        row=self.row
        if action=="restart":
            row["_deployment"]["spec"]["template"]["metadata"]["annotations"][MARK]=eid
        else:
            for k in ["replicas","ready","serving","updated","available"]:
                row[k]=desired
        self.pods()
        row["generation"]+=1
        row["observed"]=row["generation"]
        row["resource_version"]="v"+str(row["generation"])
        if self.lose:
            raise Uncertain()
        return dict(uid=row["uid"],rv=row["resource_version"],replicas=row["replicas"])
