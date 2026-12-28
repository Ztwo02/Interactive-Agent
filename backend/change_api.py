"""Human-only change control. No endpoint accepts commands, cluster addresses or credentials."""
from __future__ import annotations

import asyncio
from uuid import uuid4

from fastapi import APIRouter, Request
from pydantic import Field
from sqlalchemy import select

from . import changes as flow, identity as auth
from .change_models import Change, ChangePolicy, Decision, Execution, Revision, TargetSettings
from .change_policy import Bounds, Input, Policy, evaluate, feasible, limits, read_policy, target_for, validate_bounds
from .cluster import Cluster, inventory, public_observation
from .cluster_write import baseline, validate_live, Unsafe
from .project_api import Key, store_of
from .store import Conflict, db_time
from .toolbox import ToolError
from typing import Literal

router = APIRouter()


class Simulation(flow.Proposal):
    applicant: str = Field(min_length=36,max_length=36)
    before: int = Field(ge=1,le=100)
    policy: Policy | None = None


class NewPreview(flow.Proposal):
    run_id: str = Field(min_length=36,max_length=36)


class Draft(Input):
    preview_id: str = Field(min_length=36,max_length=36)
    follow: bool = False


class Versioned(Input):
    revision: int = Field(ge=1)


class Edited(Draft,Versioned):
    pass


class Vote(Versioned):
    level: int = Field(ge=1,le=4)
    decision: Literal["approve","reject"]
    reason: str = Field(min_length=1,max_length=256)


def account_scope(store, role):
    with store.tx(False) as db:
        who,p,_=auth.project_scope(db,role)
        return p.id,who.id


async def observe(t):
    try:
        return await Cluster(t).observe()
    except ToolError as exc:
        raise Conflict(str(exc),409) from None
    except Exception:
        raise Conflict("无法取得现场信息，请核对测试服务。",503) from None


@router.get("/targets")
def targets(request: Request, run_id: str | None = None):
    with store_of(request).tx(False) as db:
        who,p,_=auth.project_scope(db,"member" if run_id else None)
        assets=inventory(p.id)
        result={"items":[limits(db,t) for t in assets]}
        if run_id:
            _,run=flow.original(db,p.id,who.id,run_id)
            if hint:=flow.suggestion(run.text,assets):
                result["suggestion"]=hint.model_dump()
        return result


@router.get("/targets/{target_id}/status")
async def status(request: Request, target_id: str):
    store=store_of(request)
    pid,uid=await asyncio.to_thread(account_scope,store,"member")
    t=target_for(pid,target_id)
    data=await observe(t)
    if await asyncio.to_thread(account_scope,store,"member")!=(pid,uid) or target_for(pid,target_id)!=t:
        raise auth.invisible()
    return public_observation(data)


@router.put("/targets/{target_id}")
def settings(request: Request, target_id: str, body: Bounds):
    with store_of(request).tx() as db:
        who,p,_=auth.project_scope(db,"admin",lock=True)
        t=target_for(p.id,target_id)
        validate_bounds(t,body)
        row=db.get(TargetSettings,(p.id,t.id),with_for_update=True)
        if (row.version if row else 0)!=body.version:
            raise Conflict("目标配置已变化。")
        if not row:
            row=TargetSettings(project=p.id,target=t.id,resource=t.resource,version=0)
            db.add(row)
        if row.resource!=t.resource:
            raise Conflict("原目标已被替换，请重新登记。")
        row.minimum,row.maximum,row.actions=body.minimum,body.maximum,body.actions
        row.version+=1
        auth.audit(db,who.id,p.id,"bounds_changed",target_id,version=row.version)
        db.flush()
        return limits(db,t)


@router.get("/policies/default")
def policy(request: Request):
    with store_of(request).tx(False) as db:
        _,p,_=auth.project_scope(db,"admin")
        return read_policy(db,p.id).model_dump()


@router.put("/policies/default")
def configure(request: Request, body: Policy):
    with store_of(request).tx() as db:
        who,p,_=auth.project_scope(db,"admin",lock=True)
        old=db.get(ChangePolicy,p.id,with_for_update=True)
        if (old.version if old else 0)!=body.version:
            raise Conflict("策略已经更新。")
        known={t.id for t in inventory(p.id)}
        for rule in body.rules:
            if rule.target!="*" and rule.target not in known:
                raise auth.invisible()
            for stage in rule.stages:
                if any(not db.get(auth.Member,(p.id,u)) for u in stage):
                    raise auth.invisible()
        if not old:
            old=ChangePolicy(project=p.id,version=0)
            db.add(old)
        old.minutes=body.minutes
        old.rules=[entry.model_dump() for entry in body.rules]
        old.version+=1
        auth.audit(db,who.id,p.id,"policy_saved",p.id,version=old.version)
        db.flush()
        return read_policy(db,p.id).model_dump()


@router.post("/policies/default/simulate")
def simulate(request: Request, body: Simulation):
    with store_of(request).tx(False) as db:
        _,p,_=auth.project_scope(db,"admin")
        t=target_for(p.id,body.target)
        try:
            plan=evaluate(db,p.id,body.applicant,t,body.action,body.before,body.replicas,policy=body.policy)
            return dict(allowed=True, plan=plan)
        except Conflict as exc:
            return dict(allowed=False, reason=exc.reason)


@router.post("/changes/previews", status_code=201)
async def preview(request: Request, body: NewPreview):
    store=store_of(request)
    def authorize():
        with store.tx(False) as db:
            who,p,_=auth.project_scope(db,"member")
            flow.original(db,p.id,who.id,body.run_id)
            return p.id,who.id,target_for(p.id,body.target)
    pid,uid,t=await asyncio.to_thread(authorize)
    report=await observe(t)
    return await asyncio.to_thread(flow.create_preview,store,pid,uid,body.run_id,body,t,report)


@router.get("/changes/previews/{preview_id}")
def preview_read(request: Request, preview_id: str):
    with store_of(request).tx(False) as db:
        who,p,_=auth.project_scope(db,"member")
        prev=flow.preview_of(db,p.id,who.id,preview_id)
        flow.original(db,p.id,who.id,prev.run_id)
        data=flow.preview_public(prev)
        data["request_id"]=db.scalar(select(Revision.change).where(Revision.preview==prev.id))
        return data


def draft(db, body, key, rid=None):
    who,p,_=auth.project_scope(db,"member",lock=True)
    prior,save=auth.mutation(db,"draft_edit" if rid else "new_draft",key,body.model_dump(),resource=rid or "")
    if prior:
        _,existing,_=flow.allowed(db,prior)
        return flow.view(db,existing,who.id)
    prev=flow.preview_of(db,p.id,who.id,body.preview_id)
    bound=db.scalar(select(Revision).where(Revision.preview==prev.id))
    if bound:
        if rid and rid!=bound.change:
            raise Conflict("预览已绑定其他申请。")
        _,existing,_=flow.allowed(db,bound.change)
        save(existing.id)
        return flow.view(db,existing,who.id)
    flow.preview_of(db,p.id,who.id,body.preview_id,fresh=True)
    now=db_time(db)
    if rid:
        _,item,old=flow.allowed(db,rid,lock=True)
        if item.uid!=who.id or prev.run_id!=old.run_id:
            raise auth.invisible()
        flow.matches(item,body.revision)
        if item.status not in flow.EDITABLE:
            raise Conflict("此申请已结束或正在执行，不能修改。")
        item.revision+=1
    else:
        item=Change(id=str(uuid4()),project=p.id,uid=who.id,created=now,revision=1)
        db.add(item)
    item.preview,item.follow,item.status=prev.id,body.follow,"draft"
    item.level,item.reason,item.expires,item.updated=1,None,None,now
    db.flush()
    db.add(Revision(change=item.id,revision=item.revision,created=now,preview=prev.id))
    save(item.id)
    flow.signal(db,item,"draft_saved",who.id)
    return flow.view(db,item,who.id)


@router.post("/changes",status_code=201)
def create(request: Request,body: Draft,key: Key):
    with store_of(request).tx() as db:
        return draft(db,body,key)


@router.patch("/changes/{change_id}")
def edit(request: Request,change_id: str,body: Edited,key: Key):
    with store_of(request).tx() as db:
        return draft(db,body,key,change_id)


@router.post("/changes/{change_id}/submit")
async def submit(request: Request,change_id: str,body: Versioned,key: Key):
    store=store_of(request)
    def examine():
        with store.tx(False) as db:
            who,item,p=flow.allowed(db,change_id)
            if who.id!=item.uid:
                raise auth.invisible()
            flow.matches(item,body.revision)
            if item.status!="draft":
                return None
            return flow.applicable(db,p)
    def freeze(t,report):
        with store.tx() as db:
            who,project,_=auth.project_scope(db,"member",lock=True)
            _,item,p=flow.allowed(db,change_id,lock=True)
            if item.uid!=who.id:
                raise auth.invisible()
            flow.matches(item,body.revision)
            prior,save=auth.mutation(db,"submit",key,body.model_dump(),resource=item.id)
            if prior:
                return flow.view(db,item,who.id)
            if item.status!="draft" or not t or not report:
                raise Conflict("仅能提交当前草稿。")
            flow.preview_of(db,project.id,who.id,item.preview,fresh=True)
            if target_for(project.id,p.target)!=t or baseline(report)!=p.baseline:
                raise Conflict("现场配置已有变化，请重新采样。")
            try:
                validate_live(t,report,p.action,p.desired)
            except Unsafe as exc:
                raise Conflict(str(exc)) from exc
            now=db_time(db)
            item.status,item.expires="pending",now+p.plan["minutes"]*60
            db.get(Revision,(item.id,item.revision)).frozen=flow.freeze(item,p)
            flow.signal(db,item,"submitted",who.id)
            save(item.id)
            return flow.view(db,item,who.id)
    t=await asyncio.to_thread(examine)
    report=await observe(t) if t else None
    return await asyncio.to_thread(freeze,t,report)


@router.post("/changes/{change_id}/decisions")
def decide(request: Request,change_id: str,body: Vote,key: Key):
    with store_of(request).tx() as db:
        who,project,m=auth.project_scope(db,lock=True)
        _,item,prev=flow.allowed(db,change_id,lock=True)
        flow.matches(item,body.revision)
        prior,save=auth.mutation(db,"decision",key,body.model_dump(),resource=item.id)
        if prior:
            return flow.view(db,item,who.id)
        if item.status!="pending" or item.level!=body.level:
            raise Conflict("申请当前级次或状态已变化。")
        flow.validate_frozen(db,item)
        stages=prev.plan["stages"]
        own=item.uid==who.id
        if (who.id not in stages[item.level-1] or (own and prev.plan["mode"]!="self")
                or (not own and "approver" not in m.roles)):
            raise Conflict("不是当前级次的审批人。",403)
        seen={step.actor for step in flow.decisions(db,item)}
        if who.id in seen:
            raise Conflict("同一人不能重复审批。",403)
        if body.decision=="approve" and not feasible(stages[item.level:],seen|{who.id}):
            raise Conflict("请由其他人处理本级，以保留后续审批人。")
        db.add(Decision(change=item.id,revision=item.revision,level=item.level,actor=who.id,
                        decision=body.decision,reason=body.reason,created=db_time(db)))
        if body.decision=="reject":
            item.status="rejected"
        else:
            item.level+=1
            if item.level>len(stages):
                item.status="approved"
        save(item.id)
        flow.signal(db,item,"decision_recorded",who.id,level=body.level,decision=body.decision)
        db.flush()
        return flow.view(db,item,who.id)


@router.post("/changes/{change_id}/withdraw")
def withdraw(request: Request,change_id: str,body: Versioned):
    with store_of(request).tx() as db:
        auth.project_scope(db,"member",lock=True)
        who,item,_=flow.allowed(db,change_id,lock=True)
        if who.id!=item.uid:
            raise auth.invisible()
        flow.matches(item,body.revision)
        if item.status=="withdrawn":
            return flow.view(db,item,who.id)
        if item.status not in flow.WITHDRAWABLE:
            raise Conflict("执行器已领取或申请已结束，不能撤回。")
        item.status="withdrawn"
        flow.signal(db,item,"withdrawn",who.id)
        return flow.view(db,item,who.id)


@router.get("/changes")
def listing(request: Request):
    with store_of(request).tx(False) as db:
        who,p,m=auth.project_scope(db)
        rows=[]
        for item in db.scalars(select(Change).where(Change.project==p.id).order_by(Change.updated.desc())):
            try:
                flow.allowed(db,item.id)
            except Conflict:
                continue
            rows.append(flow.view(db,item,who.id))
            if len(rows)>=100:
                break
        return {"items":rows}


@router.get("/changes/{change_id}")
def one(request: Request, change_id: str):
    with store_of(request).tx(False) as db:
        who,item,_=flow.allowed(db,change_id)
        return flow.view(db,item,who.id)


def execution(db,ex_id):
    ex=db.get(Execution,ex_id)
    if not ex or ex.id!=ex_id:
        raise auth.invisible()
    who,item,_=flow.allowed(db,ex.change)
    if item.revision!=ex.revision:
        raise auth.invisible()
    return who,item,ex


@router.get("/executions/{ex_id}")
def progress(request: Request, ex_id: str):
    with store_of(request).tx(False) as db:
        _,_,ex=execution(db,ex_id)
        return flow.visible_execution(db,ex)


@router.post("/executions/{ex_id}/reconcile")
def reconcile(request: Request, ex_id: str):
    with store_of(request).tx() as db:
        who,item,ex=execution(db,ex_id)
        ex=db.get(Execution,ex_id,with_for_update=True,populate_existing=True)
        if ex.status not in {"uncertain","observing"}:
            raise Conflict("该操作没有待核对的回执。")
        # Only the executor can observe the cluster. No new write intent is created.
        ex.updated=0
        auth.audit(db,who.id,item.project,"observation_requested",ex.id)
        return {"ok":True,"mode":"observe"}
