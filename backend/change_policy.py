"""Deny-first matching and a frozen set of eligible, distinct approvers."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select

from .accounts import Member, Project, User
from .change_models import ChangePolicy, TargetSettings
from .cluster import inventory
from .store import Conflict

ACTION = Literal["restart","scale"]
OPERATION = Literal["restart","up","down"]
Mode = Literal["deny","self","review"]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)


class Rule(Input):
    name: str = Field(min_length=1, max_length=72)
    target: str = Field(pattern=r"^(\*|[a-z][a-z0-9-]{0,47})$")
    operation: OPERATION
    mode: Mode
    enabled: bool = True
    priority: int = Field(default=10,ge=0,le=1000)
    stages: list[list[str]] = Field(default_factory=list,max_length=4)

    @model_validator(mode="after")
    def check(self):
        if (self.mode=="review") != bool(self.stages):
            raise ValueError("审批规则需要审批名单。")
        if any(not stage or len(stage)>30 or len(stage)!=len(set(stage))
               or any(len(uid)!=36 for uid in stage) for stage in self.stages):
            raise ValueError("请为每级指定有效的审批人。")
        return self


class Policy(Input):
    version: int = Field(ge=0)
    minutes: int = Field(default=30,ge=1,le=1440)
    rules: list[Rule] = Field(max_length=48)


class Bounds(Input):
    version: int = Field(ge=0)
    minimum: int = Field(ge=1,le=100)
    maximum: int = Field(ge=1,le=100)
    actions: list[ACTION] = Field(max_length=2)


def target_for(pid, identifier):
    row = next((t for t in inventory(pid) if t.id == identifier), None)
    if not row:
        raise Conflict("该测试服务未登记或不可见。",404)
    return row


def limits(db, target):
    row = db.get(TargetSettings, (target.project, target.id))
    if row and row.resource != target.resource:
        raise Conflict("服务登记已变化，请由管理员核对。")
    lower = max(target.minimum, row.minimum if row else target.minimum)
    upper = min(target.maximum, row.maximum if row else target.maximum)
    actions = (row.actions if row else ["restart","scale"]) if target.writable else []
    return dict(version=row.version if row else 0, minimum=lower, maximum=upper,
                actions=sorted(actions), id=target.id, writable=target.writable,
                resource=target.resource, deployment=target.deployment, label=target.aliases[:1],
                sandbox=bool(target.owner))


def validate_bounds(t, b):
    if (not t.writable or not t.minimum<=b.minimum<=b.maximum<=t.maximum
            or len(b.actions)!=len(set(b.actions))):
        raise Conflict("只能在部署清单内收紧动作和副本范围。",422)


def read_policy(db,pid):
    row = db.get(ChangePolicy,pid)
    return Policy(version=row.version,minutes=row.minutes,rules=row.rules) if row else Policy(version=0,rules=[])


def reviewers(db,pid):
    return {u.id:(u.version,m.version) for u,m in db.execute(select(User,Member)
        .join(Member, User.id == Member.uid).where(Member.project==pid,User.active.is_(True)))
        if "approver" in m.roles}


def feasible(stages, used=frozenset()):
    if not stages:
        return True
    return any(uid not in used and feasible(stages[1:], used | {uid}) for uid in stages[0])


def operation(action, before, desired):
    if action=="restart" and desired is None:
        return "restart"
    if action=="scale" and type(desired) is int and before!=desired:
        return "up" if desired>before else "down"
    raise Conflict("副本数无需改变或动作参数不匹配。",422)


def evaluate(db, pid, applicant, target, action, before, desired, *, policy=None):
    project = db.get(Project,pid)
    member = db.get(Member,(pid,applicant))
    user = db.get(User,applicant)
    if (target.project!=pid or not project or not user or not user.active or not member
            or "member" not in member.roles or user.id!=applicant):
        raise Conflict("申请人不再拥有该项目的成员权限。",403)
    bounds=limits(db,target)
    if (not target.writable or action not in bounds["actions"] or target.environment!="test"
            or not bounds["minimum"]<=before<=bounds["maximum"]
            or (desired is not None and not bounds["minimum"]<=desired<=bounds["maximum"])):
        raise Conflict("动作或副本数超出当前目标的授权范围。",403)
    policy = policy or read_policy(db,pid)
    op=operation(action,before,desired)
    candidates=[r for r in policy.rules if r.enabled and r.target in ("*",target.id) and r.operation==op]
    if not candidates:
        raise Conflict("没有匹配的已启用审批策略。",403)
    if any(r.mode=="deny" for r in candidates):
        raise Conflict("命中禁止规则，不能提交。",403)
    best=[r for r in candidates if r.priority==max(x.priority for x in candidates)]
    if len(best)!=1:
        raise Conflict("最高优先级的审批规则冲突。")
    rule=best[0]
    people = reviewers(db,pid)
    versions = {}
    if rule.mode=="self":
        if not (target.owner==applicant and op=="restart" and "sandbox" in target.namespace.split("-")):
            raise Conflict("仅本人独占的测试沙箱可自批重启。",403)
        stages=[[applicant]]
    else:
        stages=[sorted(uid for uid in stage if uid in people and uid!=applicant) for stage in rule.stages]
        if not feasible(stages):
            raise Conflict("不同的有效审批人不足，不能跳级或由申请人代批。")
        versions={who:list(people[who]) for row in stages for who in row}
    return dict(rule=rule.name,policy=policy.version,project_version=project.version,
                actor_version=[user.version,member.version], reviewer_versions=versions,
                target=bounds,op=op,minutes=policy.minutes,stages=stages,mode=rule.mode,
                risk="较高" if op=="down" or abs((desired or before)-before)>=2 else "常规")
