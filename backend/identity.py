"""Request-local principals. Every use re-checks credentials and project membership inside SQL."""
from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass, field
from hashlib import sha256
import json
import secrets
import time
from uuid import uuid4

from argon2 import PasswordHasher
from argon2.exceptions import VerificationError
from sqlalchemy import delete, select, update

from .accounts import Audit, Department, Login, Member, Mutation, Project, Schema, Throttle, User
from .models import ProjectBudget
from .store import Conflict

hasher = PasswordHasher(time_cost=2, memory_cost=32768, parallelism=1)
ROLES = {"member", "approver", "admin"}


@dataclass(frozen=True)
class Principal:
    uid: str
    project: str
    session: str = field(repr=False)


caller: ContextVar[Principal | None] = ContextVar("caller", default=None)
trace_id: ContextVar[str] = ContextVar("trace_id", default="")


def digest(value):
    return sha256(value.encode()).hexdigest()


def audit(db, actor, project, kind, target, **info):
    db.add(Audit(id=str(uuid4()), project=project, actor=actor, resource=target, kind=kind, info=info,
                 created=time.time(), trace=trace_id.get() or str(uuid4())))


def invisible():
    return Conflict("资源不存在或不可见。", 404)


def sign_in(store, login, password, peer):
    """Throttle in shared SQL. Do the expensive hash outside the write transaction."""
    now = time.time()
    login = login.strip().casefold()
    fingerprint = digest("signin|" + login + "|" + peer)
    with store.tx(identity_only=True) as db:
        guard = db.get(Throttle, fingerprint, with_for_update=True)
        if not guard or guard.reset <= now:
            if not guard:
                guard = Throttle(id=fingerprint)
                db.add(guard)
            guard.reset, guard.count = now + 300, 0
        guard.count += 1
        if guard.count > 8:
            raise Conflict("尝试次数过多，请稍后登录。", 429)
        user = db.scalar(select(User).where(User.login == login))
        expected = user.password_hash if user else None
        active = user and user.active
    if expected:
        try:
            valid = hasher.verify(expected, password)
        except (VerificationError, ValueError):
            valid = False
    else:
        # Roughly match the work for a non-existent user.
        hasher.hash(password)
        valid = False
    if not (valid and active):
        raise Conflict("登录名或密码不正确。", 401)
    token = secrets.token_urlsafe(40)
    with store.tx(identity_only=True) as db:
        current = db.get(User, user.id, with_for_update=True)
        if not current or not current.active or current.password_hash != expected:
            raise Conflict("账号已变更，请重新登录。", 401)
        db.execute(delete(Throttle).where((Throttle.id == fingerprint) | (Throttle.reset < now)))
        db.execute(delete(Login).where(Login.expires < now))
        db.add(Login(uid=current.id, digest=digest(token), expires=now+12*3600))
        audit(db, current.id, None, "login", current.id)
    return token


def rotate_password(store, current, password):
    with store.tx(False) as db:
        user = account(db)
        expected = user.password_hash
    try:
        hasher.verify(expected, current)
    except (VerificationError, ValueError):
        raise Conflict("当前密码不正确。", 403) from None
    if password == current:
        raise Conflict("请设置与当前密码不同的新密码。", 422)
    changed = hasher.hash(password)
    with store.tx() as db:
        owner = db.get(User, user.id, with_for_update=True)
        if not owner or owner.password_hash != expected or account(db).id != user.id:
            raise Conflict("账号已发生变化，请重新登录。", 401)
        owner.password_hash = changed
        owner.version += 1
        db.execute(update(Login).where(Login.uid == owner.id).values(revoked=True))
        audit(db, owner.id, None, "password_changed", owner.id, version=owner.version)


def session_user(db, token_digest):
    row = db.get(Login, token_digest)
    if not row or row.revoked or row.expires <= time.time():
        raise Conflict("请重新登录。", 401)
    user = db.get(User, row.uid)
    if not user or not user.active:
        raise Conflict("请重新登录。", 401)
    return user


def account(db, *, owner=False):
    actor = caller.get()
    if actor is None:
        raise Conflict("请先登录个人账号。", 401)
    user = session_user(db, actor.session)
    if actor.uid != user.id:
        raise Conflict("登录状态已失效。", 401)
    if owner and not user.owner:
        raise Conflict("仅部署管理员可操作。", 403)
    return user


def project_scope(db, role=None, *, lock=False):
    who = account(db)
    scope = caller.get()
    project = db.get(Project, scope.project, with_for_update=lock)
    m = db.get(Member, (scope.project, who.id), with_for_update=lock)
    if (not m or not m.roles or not project or project.id != scope.project):
        raise invisible()
    if role and role not in m.roles:
        raise Conflict("缺少此操作需要的项目角色。", 403)
    return who, project, m


def mine(db, chat, *, role="member"):
    who, project, member = project_scope(db, role)
    if (chat.project, chat.owner_id) != (project.id, who.id):
        raise invisible()
    return who, member


def authorized(db, chat, run):
    if not db.info.get("platform"):
        return True
    if not chat.project or not chat.owner_id or not run or chat.owner_id != run.requested_by:
        return False
    user = db.get(User, chat.owner_id)
    member = db.get(Member, (chat.project, chat.owner_id))
    from .knowledge_access import blocked
    return bool(user and user.active and member and "member" in member.roles and
                (user.version, member.version) == (run.account_version, run.auth_version)
                and not blocked(db, chat, [run.host or run.id]))


def department(db, name):
    dep = db.scalar(select(Department).where(Department.name == name))
    if not dep:
        dep = Department(id=str(uuid4()), name=name)
        db.add(dep)
        db.flush()
    return dep.id


def create_user(db, login, name, team, hashed, *, owner=False):
    login = login.strip().lower()
    if db.scalar(select(User.id).where(User.login == login)):
        raise Conflict("该登录名已存在。")
    user = User(id=str(uuid4()), login=login, name=name, password_hash=hashed,
                department=department(db, team), owner=owner)
    db.add(user)
    db.flush()
    return user


def change_user(db, uid, *, active=None, password_hash=None):
    admin = account(db, owner=True)
    user = db.get(User, uid, with_for_update=True)
    if not user:
        raise invisible()
    if user.id == admin.id and active is False:
        raise Conflict("不能停用当前管理员。")
    if active is False:
        for member in db.scalars(select(Member).where(Member.uid == user.id)):
            if "admin" in member.roles:
                protect_last_admin(db, member)
    if active is not None:
        user.active = active
    if password_hash:
        user.password_hash = password_hash
    user.version += 1
    db.execute(update(Login).where(Login.uid == uid).values(revoked=True))
    audit(db, admin.id, None, "account_changed", user.id, active=user.active,
          reset=bool(password_hash), version=user.version)
    return user


def create_project(db, pid, title, uid, *, examples=False):
    if db.get(Project, pid):
        raise Conflict("项目编号已存在。")
    project = Project(id=pid, name=title, examples=examples)
    db.add(project)
    db.flush()
    db.add(ProjectBudget(project=pid))
    db.add(Member(project=pid, uid=uid, roles=["member", "admin"], version=1))
    audit(db, uid, pid, "project_created", pid)
    return project


def bootstrap(store, login, name, password, *, pid="orders", title="订单项目", examples=True):
    """First-user setup is local-only in HTTP, or an explicit deployment operator command."""
    if not store.cfg.platform:
        raise Conflict("请启用私有项目模式。", 404)
    if len(password) < 12 or len(password) > 128:
        raise Conflict("请使用 12 至 128 位个人密码。", 422)
    h = hasher.hash(password)
    with store.tx(initializing=True) as db:
        state = db.get(Schema, 1, with_for_update=True)
        if state.initialized or db.scalar(select(User.id).limit(1)):
            raise Conflict("已完成初始化。")
        user = create_user(db, login, name, "平台", h, owner=True)
        state.initialized = True
        create_project(db, pid, title, user.id, examples=examples)
        audit(db, user.id, None, "installation_initialized", user.id)
        return user.id


def protect_last_admin(db, member):
    db.get(Project, member.project, with_for_update=True)
    others = db.scalars(select(Member).join(User, User.id == Member.uid).where(
        Member.project == member.project, Member.uid != member.uid, User.active.is_(True)))
    if not any("admin" in m.roles for m in others):
        raise Conflict("项目至少需保留一名可用的管理员。")


def set_member(db, uid, roles, version):
    who, p, _ = project_scope(db, "admin", lock=True)
    if who.id == uid or set(roles) - ROLES:
        raise Conflict("不能自行授予或修改角色。", 403)
    user = db.get(User, uid)
    if not user or (not user.active and roles):
        raise invisible()
    old = db.get(Member, (p.id, uid), with_for_update=True)
    if (old.version if old else 0) != version:
        raise Conflict("成员授权版本已变更。")
    if old and "admin" in old.roles and "admin" not in roles:
        protect_last_admin(db, old)
    if not old:
        old = Member(project=p.id, uid=uid, version=0)
        db.add(old)
    old.roles = sorted(set(roles))
    old.version += 1
    p.version += 1
    audit(db, who.id, p.id, "roles_changed", uid, version=old.version, roles=old.roles)
    return old


def mutation(db, operation, key, params, *, resource=""):
    """Call after authorizing and locking the project or target. Do not store payloads."""
    actor = caller.get()
    hashed = digest(json.dumps([actor.project, actor.uid, operation, resource, key]))
    fp = digest(json.dumps(params, sort_keys=True, ensure_ascii=False))
    prior = db.get(Mutation, hashed, with_for_update=True)
    if prior:
        if prior.fingerprint != fp:
            raise Conflict("相同请求键对应的参数不同。")
        return prior.target, None
    def save(target):
        db.add(Mutation(digest=hashed, actor=actor.uid, project=actor.project, kind=operation,
                        fingerprint=fp, target=target, created=time.time()))
    return None, save
