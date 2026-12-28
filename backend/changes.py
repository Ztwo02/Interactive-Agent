"""Generate a read-only proposal. Only an authenticated human can create and submit a request."""
from __future__ import annotations

import asyncio
import re
from uuid import uuid4

from sqlalchemy import select

from . import identity as auth
from .accounts import User
from .change_models import Change, Preview, Decision, ResourceGuard, Revision, Execution, Attempt, FollowUp
from .change_policy import ACTION, evaluate, target_for, feasible
from .cluster import Cluster, inventory, public_observation
from .cluster_write import baseline, validate_live, Unsafe
from .knowledge_access import blocked
from .models import Chat, Run
from .store import Conflict, db_time, iso, record
from .toolbox import Args, ToolError
from pydantic import Field

EDITABLE={"draft","pending","approved","stale","expired"}
WITHDRAWABLE={"draft","pending","approved"}
BUSY={"checking","submitting","observing","uncertain"}
ACTIONS={"restart":"滚动重启","up":"扩容","down":"缩容"}


class Proposal(Args):
    target: str = Field(pattern=r"^[a-z][a-z0-9-]{0,47}$")
    action: ACTION
    replicas: int | None = Field(default=None,ge=1,le=100)


def original(db, pid, uid, rid):
    r = db.get(Run,rid)
    c = db.get(Chat,r.sid) if r else None
    if (not r or r.id!=rid or not c or c.project!=pid or c.owner_id!=uid or r.requested_by!=uid
            or r.status in {"queued","cancelled","unknown","failed"} or blocked(db,c,[r.host or r.id])):
        raise auth.invisible()
    return c, r


def suggestion(text, targets):
    """Only prefill from the user's current text. Never use generated prose, history or documents."""
    if re.search(r"不要|不必|别执行|取消|禁止|无需|暂不|不想|仅(?:需|查|看)|只(?:查|看|读|诊断|考虑)|能否|可否|是否|可以吗|吗[?？。]?$|可行性|为什么|如何|怎么|原因|假设|示例|如果", text):
        return None
    if not re.search(r"申请|准备|请帮我|请将|帮我|生成|创建|发起|预览|计划将|提交|我要", text):
        return None
    matches = [t for t in targets if any(
        re.search(r"(?<![a-z0-9_-])"+re.escape(name)+r"(?![a-z0-9_-])", text, re.I)
        for name in (t.id, t.deployment, *t.aliases))]
    if len(matches) != 1 or not matches[0].writable:
        return None
    target = matches[0].id
    numbers = re.findall(r"(?:调整为|调整到|到|至|为|设成|设为|改成|改为)\s*(\d+)(?![.\d])\s*(?:个|副本)?", text)
    if "重启" in text:
        if numbers or re.search(r"缩容|扩容", text):
            return None
        return Proposal(target=target, action="restart")
    if (not re.search(r"扩容|缩容|副本|调整", text) or ("扩容" in text and "缩容" in text)
            or len(numbers)!=1 or len(numbers[0])>3 or not 1<=int(numbers[0])<=100
            or re.search(r"\d+\s*(?:或|还是|[～~/-])\s*\d+", text)):
        return None
    return Proposal(target=target, action="scale", replicas=int(numbers[0]))


def deliberate(text, target, args):
    return suggestion(text, inventory(target.project)) == args and args.target == target.id


def preview_public(p):
    op=p.plan["op"]
    title=ACTIONS[op]+" · "+p.target
    before=p.baseline["replicas"]
    after=p.desired if p.action=="scale" else before
    impact={"up":"增加计算和内存占用","down":"减少可用容量，须确认剩余负载",
            "restart":"逐批替换现有 Pod，连接可能短暂中断"}[op]
    return dict(id=p.id,run_id=p.run_id,target=p.target,resource=p.baseline["resource"],
                resource_uid=p.baseline["uid"],title=title,before=before,after=after,action=p.action,
                desired=p.desired,impact=impact,plan=p.plan,sample=p.sample,
                created_at=iso(p.created),expires_at=iso(p.expires))


def create_preview(store, pid, uid, rid, args, target, observation, *, job=None):
    from .retrieval import guard
    with store.tx() as db:
        guard(db,pid,uid,job,rid)
        c,r=original(db,pid,uid,rid)
        if target_for(pid,args.target)!=target:
            raise Conflict("目标配置已变更。")
        if job and not deliberate(r.text,target,args):
            raise Conflict("只有明确指定目标和动作的申请才可生成预览。",403)
        try:
            validate_live(target, observation, args.action, args.replicas)
        except Unsafe as exc:
            raise Conflict(str(exc)) from exc
        plan=evaluate(db,pid,uid,target,args.action,observation["replicas"],args.replicas)
        now=db_time(db)
        p=Preview(id=str(uuid4()),project=pid,uid=uid,run_id=rid,target=target.id,
                  action=args.action,desired=args.replicas,plan=plan,baseline=baseline(observation),
                  sample=public_observation(observation),created=now,expires=now+600)
        db.add(p)
        if not db.get(ResourceGuard,target.resource,with_for_update=True):
            db.add(ResourceGuard(resource=target.resource))
        auth.audit(db,uid,pid,"preview_created",p.id,run=rid)
        return preview_public(p)


def add_proposals(box, store, job, targets):
    if not any(t.writable for t in targets):
        return
    box.proof.proposal = lambda text: suggestion(text, targets)
    async def propose(rid, args):
        from .retrieval import guard
        def prepare():
            with store.tx(False) as db:
                guard(db,job.project,job.owner,job,rid)
                _,r=original(db,job.project,job.owner,rid)
                t=target_for(job.project,args.target)
                if (rid in box.proof.clarify or not deliberate(r.text,t,args)
                        or not t.writable or t not in targets):
                    raise ToolError("请明确申请动作和唯一目标，诊断问题不会生成申请。")
                return t, r.text
        try:
            target, text=await asyncio.to_thread(prepare)
            observation=await Cluster(target).observe()
            if args.action=="scale" and (("扩容" in text and args.replicas<=observation["replicas"])
                    or ("缩容" in text and args.replicas>=observation["replicas"])):
                raise ToolError("当前副本数和用户要求的调整方向不一致。")
            p=await asyncio.to_thread(create_preview,store,job.project,job.owner,rid,args,target,observation,job=job)
            return {"preview":{k:p[k] for k in ("id","target","before","after","impact","title")},
                    "observation":p["sample"], "status":"仅生成预览，尚未建单或执行。"}
        except Conflict as exc:
            raise ToolError(exc.reason) from None
    box.add("change_preview","只在用户明确要求生成变更申请时准备预览。指定 target 和 action。"
            "scale 还要填最终副本数 replicas。禁止直接提交或执行。",Proposal,propose)


def preview_of(db, pid, uid, key, *, fresh=False):
    p=db.get(Preview,key)
    if not p or (p.id,p.project,p.uid)!=(key,pid,uid):
        raise auth.invisible()
    if fresh:
        if p.expires <= db_time(db):
            raise Conflict("预览已过期，请重新采样。")
        original(db,pid,uid,p.run_id)
        applicable(db, p)
    return p


def applicable(db, p):
    t=target_for(p.project,p.target)
    plan=evaluate(db,p.project,p.uid,t,p.action,p.baseline["replicas"],p.desired)
    if plan!=p.plan:
        raise Conflict("审批策略、人员或目标授权已变化，请重新采样并申请。")
    return t


def decisions(db, item):
    return list(db.scalars(select(Decision).where(Decision.change==item.id,
        Decision.revision==item.revision).order_by(Decision.level)))


def validate_frozen(db, item, *, approved=False):
    p=db.get(Preview,item.preview)
    rev=db.get(Revision,(item.id,item.revision))
    if (not rev or not rev.frozen or not p or (p.project,p.uid,p.id)!=(item.project,item.uid,rev.preview)
            or rev.frozen!=freeze(item,p)):
        raise Conflict("审批版本与冻结内容不一致。")
    if item.expires<=db_time(db):
        raise Conflict("审批已过期。")
    original(db,item.project,item.uid,p.run_id)
    applicable(db,p)
    seen=set()
    rows=decisions(db,item)
    levels=p.plan["stages"]
    if len(rows)!=item.level-1 or (approved and len(rows)!=len(levels)):
        raise Conflict("审批步骤尚未完成。")
    for pos,d in enumerate(rows):
        if (pos>=len(levels) or d.level!=pos+1 or d.actor not in levels[pos]
                or d.actor in seen or d.decision!="approve"):
            raise Conflict("审批记录无法核验。")
        seen.add(d.actor)
    return p


def freeze(item, p):
    return dict(project=item.project,uid=item.uid,preview=p.id,run_id=p.run_id,revision=item.revision,
                baseline=p.baseline,target=p.target,action=p.action,desired=p.desired,
                policy=p.plan,expires=round(item.expires,3),follow=item.follow)


def signal(db, item, kind, actor, **extra):
    p=db.get(Preview,item.preview)
    run=db.get(Run,p.run_id)
    chat=db.get(Chat,run.sid, with_for_update=True)
    item.updated=db_time(db)
    auth.audit(db,actor,item.project,kind,item.id,revision=item.revision,status=item.status,**extra)
    record(db,chat,run,"change_status",request_id=item.id,revision=item.revision,status=item.status)


def allowed(db, change_id, *, lock=False):
    who,project,m=auth.project_scope(db)
    item=db.get(Change,change_id,with_for_update=lock)
    if not item or item.project!=project.id or item.id!=change_id:
        raise auth.invisible()
    p=db.get(Preview,item.preview)
    if item.uid==who.id and "member" in m.roles:
        return who,item,p
    if (item.status!="draft" and "approver" in m.roles and any(who.id in stage for stage in p.plan["stages"])
            and who.id!=item.uid):
        return who,item,p
    raise auth.invisible()


def matches(item, revision):
    if item.revision!=revision:
        raise Conflict("旧版本不能继续操作，请重新打开申请。")


def visible_execution(db, ex):
    attempt=db.get(Attempt,ex.id)
    task=db.get(FollowUp,(ex.change,ex.revision))
    return dict(id=ex.id,request_id=ex.change,revision=ex.revision,status=ex.status,worker=ex.owner,
                created_at=iso(ex.created),updated_at=iso(ex.updated),observation=ex.observed,
                intent_at=iso(attempt.sent) if attempt else None,
                accepted_at=iso(attempt.accepted) if attempt and attempt.accepted else None,
                receipt=attempt.receipt if attempt else None,follow_up_run_id=task.run_id if task else None)


def effective(db, item, p):
    now=db_time(db)
    state, reason=item.status,item.reason
    if state in WITHDRAWABLE and (item.expires or p.expires)<=now:
        state,reason="expired","审批或预览已过期。"
    if state in {"pending","approved"}:
        try:
            validate_frozen(db,item)
        except (Conflict,ToolError):
            state,reason="stale","权限、策略、资料或服务配置已变化，请重新申请。"
    return state, reason


def view(db, item, uid):
    p=db.get(Preview,item.preview)
    chain=p.plan["stages"]
    state,reason=effective(db,item,p)
    actions=decisions(db,item)
    previous={step.actor for step in actions}
    can_vote=(state=="pending" and item.level<=len(chain) and uid in chain[item.level-1]
              and uid not in previous and feasible(chain[item.level:],previous|{uid}))
    participants={who for group in chain for who in group}|{item.uid}
    names={u.id:u.name for u in db.scalars(select(User).where(User.id.in_(participants)))}
    execution=db.scalar(select(Execution).where(Execution.change==item.id,Execution.revision==item.revision))
    info=preview_public(p)
    if item.uid!=uid:
        info.pop("run_id",None)
    return dict(id=item.id,preview=info,revision=item.revision,created_at=iso(item.created),
          expires_at=iso(item.expires or p.expires), status=state,reason=reason,follow=item.follow,
          applicant=item.uid,names=names,mine=uid==item.uid,level=item.level,can_decide=can_vote,
          can_withdraw=uid==item.uid and item.status in WITHDRAWABLE,
          steps=[dict(level=d.level,actor=d.actor,decision=d.decision,at=iso(d.created),
                   reason=d.reason) for d in actions],execution=visible_execution(db,execution) if execution else None)
