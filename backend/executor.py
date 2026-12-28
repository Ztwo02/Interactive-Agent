"""A leased observer may take over. A recorded mutation intent is never resent."""
from __future__ import annotations

import asyncio
from contextlib import suppress
from dataclasses import dataclass
import logging
import os
from uuid import uuid4

from sqlalchemy import and_, or_, select

from . import changes as flow, identity
from .accounts import Project
from .change_models import Change, Preview, Execution, Attempt, FollowUp, ResourceGuard
from .change_policy import target_for
from .cluster import public_observation
from .cluster_write import Writer, resolve_executor, validate_live, Unsafe, baseline
from .models import Run, Chat, ProjectBudget
from .store import Conflict, Store, arrange, db_time, record, waiting
from .toolbox import ToolError

log = logging.getLogger(__name__)
# Actor identifies the logical service. Keep both full Pod/process IDs in structured audit data.
SERVICE = "change-executor"


@dataclass(frozen=True)
class Ticket:
    project: str
    change: str
    execution: str
    claim: str
    preview: Preview


def _verify_target(pid, preview, target):
    expected = target_for(pid,preview.target)
    if (target.model_dump(exclude={"executor","reader","ca"}) !=
            expected.model_dump(exclude={"executor","reader","ca"})
            or target.resource != preview.baseline["resource"]):
        raise Unsafe("执行资源与登记清单不一致。")


def _lock(db, ticket, statuses):
    db.get(Project,ticket.project,with_for_update=True)
    item=db.get(Change,ticket.change,with_for_update=True)
    ex=db.get(Execution,ticket.execution,with_for_update=True)
    guard=db.get(ResourceGuard,ticket.preview.baseline["resource"],with_for_update=True)
    if (not item or not ex or not guard or item.project!=ticket.project or ex.claim!=ticket.claim
            or ex.change!=item.id or ex.revision!=item.revision or item.preview!=ticket.preview.id
            or ex.status!=item.status or ex.status not in statuses or guard.execution!=ex.id):
        raise Conflict("执行版本或租约已失效。")
    return item,ex,guard


def _follow(db, item, ex, worker):
    if not item.follow or db.get(FollowUp,(item.id,item.revision)):
        return
    p=db.get(Preview,item.preview)
    previous=db.get(Run,p.run_id)
    c=db.get(Chat,previous.sid,with_for_update=True)
    if (not identity.authorized(db,c,previous) or c.owner_id!=item.uid or c.project!=item.project
            or c.paused or c.stopping):
        identity.audit(db,SERVICE,item.project,"follow_up_skipped",ex.id,worker_id=worker)
        return
    queue=waiting(db,c)
    if len(queue)>=db.get(ProjectBudget,item.project).queue_limit:
        identity.audit(db,SERVICE,item.project,"follow_up_skipped",ex.id,worker_id=worker)
        return
    rid=str(uuid4())
    run=Run(id=rid,sid=c.id,created=db_time(db),requested_by=item.uid,auth_version=previous.auth_version,
            account_version=previous.account_version,
            text=f"复查 {p.target} 的当前就绪情况和可用副本，仅做诊断。")
    if c.active or queue:
        run.kind,run.status="queue","queued"
        arrange(db,c,queue+[run])
    else:
        run.kind,run.status,run.host="message","pending",rid
        c.active=rid
    db.add(run)
    db.flush()
    db.add(FollowUp(change=item.id,revision=item.revision,run_id=rid))
    record(db,c,run,run.status,request_id=item.id,execution_id=ex.id)
    identity.audit(db,SERVICE,item.project,"follow_up_created",ex.id,worker_id=worker,run=rid)


def _state(worker, db, ticket, item, ex, guard, status, reason=None, sample=None):
    previous=ex.status
    item.status=ex.status=status
    item.reason=reason
    ex.updated=db_time(db)
    if sample is not None:
        ex.observed=sample
    if status in {"verified","failed","stale","expired"}:
        guard.execution=None
    if previous!=status:
        flow.signal(db,item,"execution_"+status,SERVICE,execution_id=ex.id,
                    worker_id=worker,owner_worker_id=ex.owner)
        if status=="verified":
            _follow(db,item,ex,worker)


class Executor:
    def __init__(self, store, name, *, writer=None, window=150):
        if not store.cfg.platform or store.cfg.restore:
            raise RuntimeError("恢复或非项目模式禁止启动变更执行器。")
        self.store=store
        self.name=name[:96]
        self.writer=writer or (lambda p,t: Writer(resolve_executor(p,t)))
        self.window=window

    def claim(self):
        with self.store.tx(False) as db:
            now=db_time(db)
            todo=db.execute(select(Change.project,Change.id).where(or_(Change.status=="approved",
                and_(Change.status=="pending",Change.expires<=now))).order_by(Change.updated).limit(16)).all()
        for pid, cid in todo:
            with self.store.tx() as db:
                db.get(Project,pid,with_for_update=True)
                item=db.get(Change,cid,with_for_update=True)
                if not item or item.status not in {"pending","approved"}:
                    continue
                now=db_time(db)
                if item.expires<=now:
                    item.status,item.reason="expired","审批已过期，未写入集群。"
                    flow.signal(db,item,"approval_expired",SERVICE,worker_id=self.name)
                    continue
                if item.status!="approved":
                    continue
                try:
                    p=flow.validate_frozen(db,item,approved=True)
                except (Conflict,ToolError):
                    item.status,item.reason="stale","审批资格或参数已变化，请重新申请。"
                    flow.signal(db,item,"approval_invalid",SERVICE,worker_id=self.name)
                    continue
                guard=db.get(ResourceGuard,p.baseline["resource"],with_for_update=True)
                if not guard or guard.execution:
                    item.status,item.reason="stale","同一工作负载有未解决的操作，请先核查并重新申请。"
                    flow.signal(db,item,"resource_locked",SERVICE,worker_id=self.name)
                    continue
                eid=str(uuid4())
                ex=Execution(id=eid,change=item.id,revision=item.revision,status="checking",
                    owner=self.name,claim=str(uuid4()),created=now,updated=now,deadline=now+self.window)
                guard.execution=eid
                item.status=ex.status
                db.add(ex)
                flow.signal(db,item,"execution_claimed",SERVICE,worker_id=self.name,execution_id=eid)
                return Ticket(pid,cid,eid,ex.claim,p)
        return None

    def intent(self,ticket,target,sample):
        """Commit the one-way boundary before any real network write."""
        with self.store.tx() as db:
            item,ex,guard=_lock(db,ticket,{"checking"})
            try:
                p=flow.validate_frozen(db,item,approved=True)
                _verify_target(item.project,p,target)
                if (baseline(sample)!=p.baseline or p.baseline!=ticket.preview.baseline
                        or p.action!=ticket.preview.action or p.desired!=ticket.preview.desired
                        or ex.deadline<=db_time(db)):
                    raise Unsafe("执行前检测到现场或参数变化，请重新申请。")
                validate_live(target,sample,p.action,p.desired)
            except (Unsafe,Conflict,ToolError):
                _state(self.name,db,ticket,item,ex,guard,"stale","执行前条件或批准内容已变化，未提交。")
                return False
            if db.get(Attempt,ex.id):
                raise Conflict("请求已有提交记录。")
            db.add(Attempt(execution=ex.id,resource_version=sample["resource_version"],
                    sent=db_time(db),previous_pods=[p["uid"] for p in sample["pods"]]))
            _state(self.name,db,ticket,item,ex,guard,"submitting")
            return True

    def fail(self,ticket,submitted,reason,*,definite=False):
        with suppress(Conflict), self.store.tx() as db:
            item,ex,guard=_lock(db,ticket,{"submitting"} if submitted else {"checking"})
            status=("failed" if definite else "uncertain") if submitted else "stale"
            _state(self.name,db,ticket,item,ex,guard,status,reason)

    def receipt(self,ticket,receipt):
        with self.store.tx() as db:
            item,ex,guard=_lock(db,ticket,{"submitting"})
            row=db.get(Attempt,ex.id)
            row.receipt,row.accepted=receipt,db_time(db)
            _state(self.name,db,ticket,item,ex,guard,"observing")

    def is_current(self,ticket):
        with self.store.tx(False) as db:
            ex=db.get(Execution,ticket.execution)
            return bool(ex and ex.claim==ticket.claim and ex.status=="checking" and ex.change==ticket.change)

    async def submit(self,ticket):
        if not await asyncio.to_thread(self.is_current,ticket):
            return
        p=ticket.preview
        sent=False
        try:
            client=self.writer(ticket.project,p.target)
            _verify_target(ticket.project,p,client.t)
            sample=await client.observe()
            if baseline(sample)!=p.baseline:
                raise Unsafe("目标身份、模板、代次或原副本数已改变，需要重新审批。")
            await client.preflight(sample,p.action,p.desired,ticket.execution)
            if not await asyncio.to_thread(self.intent,ticket,client.t,sample):
                return
            sent=True
            result=await client.apply(sample,p.action,p.desired,ticket.execution)
            await asyncio.to_thread(self.receipt,ticket,result)
        except Conflict:
            # Duplicate tickets fail their SQL compare-and-set. The original holder owns the outcome.
            return
        except Unsafe as exc:
            await asyncio.to_thread(self.fail,ticket,sent,str(exc),definite=True)
        except Exception as exc:
            log.warning("Change %s requires review (%s)",ticket.execution,type(exc).__name__)
            reason="集群受理情况未知，禁止自动重发。" if sent else "执行前检查未通过，未发送变更。"
            await asyncio.to_thread(self.fail,ticket,sent,reason)

    def take_observation(self, *, now_id=None):
        with self.store.tx(False) as db:
            now=db_time(db)
            stmt=select(Change.project,Change.id,Execution.id).join(Execution,Execution.change==Change.id)
            if now_id:
                stmt=stmt.where(Execution.id==now_id,Execution.status.in_(["observing","uncertain"]))
            else:
                stmt=stmt.where(or_(
                    and_(Execution.status=="observing",Execution.updated<now-1.8),
                    and_(Execution.status=="uncertain",Execution.updated<now-45),
                    and_(Execution.status.in_(["checking","submitting"]),Execution.updated<now-90)))
            task=db.execute(stmt.order_by(Execution.updated).limit(1)).first()
        if not task:
            return None
        pid,cid,eid=task
        with self.store.tx() as db:
            db.get(Project,pid,with_for_update=True)
            item=db.get(Change,cid,with_for_update=True)
            ex=db.get(Execution,eid,with_for_update=True)
            preview=db.get(Preview,item.preview)
            if ex.status not in flow.BUSY or item.status!=ex.status or item.revision!=ex.revision:
                return None
            now=db_time(db)
            delay={"observing":1.8,"uncertain":45,"checking":90,"submitting":90}
            if (not now_id and ex.updated>now-delay[ex.status]) or (now_id and ex.status in {"checking","submitting"}):
                return None
            ex.claim,ex.updated=str(uuid4()),now
            ticket=Ticket(pid,cid,eid,ex.claim,preview)
            guard=db.get(ResourceGuard,preview.baseline["resource"],with_for_update=True)
            if not guard or guard.execution!=ex.id:
                raise Conflict()
            if ex.status=="checking":
                _state(self.name,db,ticket,item,ex,guard,"stale","预检进程已失联，未产生提交记录。")
                return None
            if ex.status=="submitting":
                _state(self.name,db,ticket,item,ex,guard,"uncertain","执行器在提交后失联，禁止自动重发。")
            return ticket

    def report(self,ticket,sample,health):
        with self.store.tx() as db:
            item,ex,guard=_lock(db,ticket,{"observing","uncertain"})
            attempt=db.get(Attempt,ex.id)
            p=ticket.preview
            def change(state,reason=None):
                evidence=({**public_observation(sample),"health":health} if sample else None)
                _state(self.name,db,ticket,item,ex,guard,state,reason,evidence)
                return state
            if not sample:
                if db_time(db)>ex.deadline:
                    return change("uncertain","无法取得现场证据，请核查。")
                return change(ex.status,"等待现场恢复。")
            if sample["uid"]!=p.baseline["uid"] or sample["resource"]!=p.baseline["resource"]:
                return change("uncertain","资源已被替换，无法核对本次变更。")
            current=baseline(sample)
            if p.action=="restart":
                if current["marker"]!=ex.id:
                    return change("uncertain","尚未核对到本次重启标记。")
                if not attempt.accepted:
                    attempt.accepted=db_time(db)
                    attempt.receipt={"recovered_by":"restart_annotation","uid":sample["uid"]}
            elif not attempt.accepted:
                text="目标已达，归属待核查。" if current["replicas"]==p.desired else "未取得本次扩缩容的回执。"
                return change("uncertain",text)
            elif current["template"]!=p.baseline["template"]:
                return change("uncertain","调整副本时发现模板变化，请核查。")
            if current["generation"]!=p.baseline["generation"]+1:
                return change("uncertain","出现其他配置代次，需人工核查。")
            desired=p.desired if p.action=="scale" else p.baseline["replicas"]
            if current["replicas"]!=desired or sample.get("autoscaling") is not False:
                return change("uncertain","副本数或控制器状态有变化，请核查。")
            active={pod["uid"] for pod in sample["pods"] if pod["ready"] and not pod["terminating"]}
            good=(sample["observed"]==sample["generation"] and len(active)==len(sample["pods"])==desired
                  and all(sample[k]==desired for k in ("ready","available","updated","serving"))
                  and (p.action!="restart" or not active.intersection(attempt.previous_pods)))
            if good and health:
                return change("verified")
            if db_time(db)>=ex.deadline:
                return change("failed","集群已受理，副本或服务探测未按时就绪。恢复操作需新审批。")
            return change("observing","集群已受理，等待所有副本可用和服务探测通过。")

    async def observe(self,ticket):
        try:
            client=self.writer(ticket.project,ticket.preview.target)
            _verify_target(ticket.project,ticket.preview,client.t)
            sample=await client.observe()
            health=await client.health()
        except Exception:
            sample,health=None,False
        return await asyncio.to_thread(self.report,ticket,sample,health)

    async def once(self, stop=None):
        observe=await asyncio.to_thread(self.take_observation)
        if observe:
            await self.observe(observe)
        if stop and stop.is_set():
            return bool(observe)
        ticket=await asyncio.to_thread(self.claim)
        if ticket:
            await self.submit(ticket)
        return bool(observe or ticket)


async def main():
    from .config import Settings
    from .lifecycle import supervise
    if not os.getenv("IA_EXECUTOR_TARGETS_FILE"):
        raise RuntimeError("未指定独立执行清单，禁止运行。")
    store=Store(Settings.read())
    try:
        store.initialize()
        executor=Executor(store,store.cfg.worker)
        async def serve(stop):
            while not stop.is_set():
                try:
                    if await executor.once(stop):
                        continue
                except Exception as exc:
                    log.warning("Executor paused (%s)",type(exc).__name__)
                await asyncio.sleep(1.5)
        await supervise(store, serve)
    finally:
        store.engine.dispose()


if __name__=="__main__":
    asyncio.run(main())
