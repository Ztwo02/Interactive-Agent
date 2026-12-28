"""Personal sessions, deployment bootstrap and project administration."""
from __future__ import annotations

import asyncio
import re
import secrets
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Header, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator
from sqlalchemy import case, func, select

from . import identity as auth
from . import ledger
from .accounts import Audit, Department, Login, Member, Project, Schema, User
from .models import Chat, ModelAttempt, ProjectBudget, Run
from .store import Conflict, iso, record

deployment = APIRouter(prefix="/api/v2")
project_routes = APIRouter()
Host = re.compile(r"(?:localhost|127\.0\.0\.1|\[::1\])(?::[0-9]{1,5})?", re.I)
Slug = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9-]{0,47}$")]
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
LoginName = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][a-zA-Z0-9._@-]{1,63}$")]
Key = Annotated[str, Header(alias="Idempotency-Key", pattern=r"^[!-~]{1,128}$")]


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class LoginBody(Body):
    login: LoginName
    password: str = Field(min_length=1, max_length=128, repr=False)


class NewUser(LoginBody):
    name: Name
    department: Name = "平台"
    password: str = Field(min_length=12, max_length=128, repr=False)


class Setup(LoginBody):
    name: Name
    password: str = Field(min_length=12, max_length=128, repr=False)


class PasswordChange(Body):
    current: str = Field(min_length=1, max_length=128, repr=False)
    password: str = Field(min_length=12, max_length=128, repr=False)


class UserUpdate(Body):
    active: bool | None = None
    password: str | None = Field(None, min_length=12, max_length=128, repr=False)

    @model_validator(mode="after")
    def check(self):
        if self.active is None and self.password is None:
            raise ValueError("请选择停用、恢复或密码重置。")
        return self


class NewProject(Body):
    id: Slug
    name: Name
    examples: bool = False


class Access(Body):
    roles: list[Literal["member", "admin", "approver"]] = Field(max_length=3)
    version: int = Field(ge=0)


class Limits(Body):
    version: int = Field(ge=1)
    parallel: int = Field(ge=1, le=128)
    daily: int = Field(ge=1, le=10**11)
    request_limit: int = Field(ge=1, le=4_000_000)
    queue_limit: int = Field(ge=1, le=128)
    tool_limit: int = Field(ge=1, le=12)


class UsageCorrection(Body):
    input_tokens: int = Field(ge=0, le=10**8, strict=True)
    output_tokens: int = Field(ge=0, le=10**8, strict=True)
    reference: str = Field(pattern=r"^[a-zA-Z0-9._-]{3,96}$")


def store_of(request):
    return request.app.state.store


def is_local(request):
    return (not store_of(request).cfg.origin and request.client is not None
            and request.client.host in request.app.state.local_peers
            and Host.fullmatch(request.headers.get("host", "")) is not None)


def origin(request: Request):
    cfg = store_of(request).cfg
    if not cfg.platform:
        raise auth.invisible()
    host = request.headers.get("host", "")
    actual = request.headers.get("origin")
    expected = cfg.origin or f"http://{host}"
    if (len(request.headers.getlist("host")) != 1 or len(request.headers.getlist("origin")) > 1
            or request.headers.get("sec-fetch-site") == "cross-site"
            or (not cfg.origin and not is_local(request))
            or (cfg.origin and expected != f"https://{host}")
            or (actual and actual != expected)):
        raise Conflict("请通过部署配置的同源地址访问。", 403)
    if request.method not in ("GET", "HEAD") and actual != expected:
        raise Conflict("写入请求必须携带同源 Origin。", 403)


def cookie(request):
    if store_of(request).cfg.origin:
        return "__Host-ia"
    # A workspace may have more than one API listener. All replicas share this name.
    return "ia-local-" + auth.digest(store_of(request).cfg.workspace)[:16]


def _read_scope(request, raw):
    pid = request.path_params.get("pid", "")
    with store_of(request).tx(False) as db:
        user = auth.session_user(db, auth.digest(raw))
        return auth.Principal(user.id, pid, auth.digest(raw))


async def authenticated(request: Request):
    origin(request)
    raw = request.cookies.get(cookie(request))
    if not raw or len(raw) > 128:
        raise Conflict("请登录个人账号。", 401)
    if request.method not in ("GET", "HEAD"):
        received = request.headers.get("x-ia-csrf", "")
        if not secrets.compare_digest(received.encode(), auth.digest("csrf/" + raw).encode()):
            raise Conflict("页面已过期，请刷新后再操作。", 403)
    value = await asyncio.to_thread(_read_scope, request, raw)
    marker = auth.caller.set(value)
    try:
        yield
    finally:
        auth.caller.reset(marker)


def member_only(request: Request):
    with store_of(request).tx(False) as db:
        auth.project_scope(db)


def available(request):
    with store_of(request).tx(False) as db:
        schema = db.get(Schema, 1)
        return not schema.initialized


def entry(request: Request):
    if not store_of(request).cfg.platform:
        return {"platform": False}
    origin(request)
    return {"platform": True, "setup": available(request),
            "local_setup": bool(is_local(request) and store_of(request).cfg.embedded),
            "read_only": store_of(request).cfg.restore}


def log_in(request, response, body):
    store = store_of(request)
    token = auth.sign_in(store, body.login, body.password, request.client.host if request.client else "unknown")
    response.set_cookie(cookie(request), token, secure=bool(store.cfg.origin), httponly=True,
                        samesite="strict", path="/")
    return {"csrf": auth.digest("csrf/" + token)}


@deployment.post("/auth/setup", status_code=201)
def setup(request: Request, response: Response, body: Setup):
    origin(request)
    store = store_of(request)
    if not is_local(request) or not store.cfg.embedded or not available(request) or store.cfg.restore:
        raise Conflict("此入口仅供本机首次设置，分离部署请由管理员初始化。", 403)
    auth.bootstrap(store, body.login, body.name, body.password)
    return log_in(request, response, body)


@deployment.post("/auth/login")
def login(request: Request, response: Response, body: LoginBody):
    origin(request)
    return log_in(request, response, body)


personal = APIRouter(dependencies=[Depends(authenticated)])


@personal.post("/auth/logout")
def logout(request: Request, response: Response):
    with store_of(request).tx(identity_only=True) as db:
        user = auth.account(db)
        db.get(Login, auth.caller.get().session, with_for_update=True).revoked = True
        auth.audit(db, user.id, None, "logout", user.id)
    response.delete_cookie(cookie(request), path="/", secure=bool(store_of(request).cfg.origin),
                           httponly=True, samesite="strict")
    return {"ok": True}


def public_user(db, u):
    return dict(id=u.id, login=u.login, name=u.name, department=db.get(Department, u.department).name,
                active=u.active, owner=u.owner, version=u.version)


@personal.get("/me")
def me(request: Request):
    with store_of(request).tx(False) as db:
        user = auth.account(db)
        raw = request.cookies[cookie(request)]
        return dict(**public_user(db, user), csrf=auth.digest("csrf/" + raw))


@personal.put("/me/password")
def update_password(request: Request, body: PasswordChange):
    auth.rotate_password(store_of(request), body.current, body.password)
    return {"ok": True}


@personal.get("/projects")
def projects(request: Request):
    from .cluster import inventory
    from .toolbox import ToolError

    def targets(project, roles):
        try:
            registered = inventory(project) if "member" in roles else []
        except ToolError:
            registered = []
        return dict(targets=[t.id for t in registered],
                    writable=[t.id for t in registered if t.writable])

    with store_of(request).tx(False) as db:
        user = auth.account(db)
        rows = db.execute(select(Project, Member).join(Member, Member.project == Project.id)
                          .where(Member.uid == user.id).order_by(Project.name))
        return {"items": [dict(id=p.id, name=p.name, roles=m.roles, examples=p.examples,
                               **targets(p.id, m.roles), version=m.version) for p, m in rows if m.roles]}


@personal.post("/projects", status_code=201)
def create_project(request: Request, body: NewProject):
    with store_of(request).tx() as db:
        who = auth.account(db, owner=True)
        project = auth.create_project(db, body.id, body.name, who.id, examples=body.examples)
        return {"id": project.id, "name": project.name}


@personal.get("/users")
def list_users(request: Request):
    with store_of(request).tx(False) as db:
        auth.account(db, owner=True)
        return {"items": [public_user(db, u) for u in db.scalars(select(User).order_by(User.login))]}


@personal.post("/users", status_code=201)
def create_user(request: Request, body: NewUser):
    store = store_of(request)
    with store.tx(False) as db:
        auth.account(db, owner=True)
    h = auth.hasher.hash(body.password)
    with store.tx() as db:
        admin = auth.account(db, owner=True)
        user = auth.create_user(db, body.login, body.name, body.department, h)
        auth.audit(db, admin.id, None, "user_created", user.id)
        return public_user(db, user)


@personal.patch("/users/{uid}")
def update_user(request: Request, uid: str, body: UserUpdate):
    store = store_of(request)
    with store.tx(False) as db:
        auth.account(db, owner=True)
    h = auth.hasher.hash(body.password) if body.password else None
    with store.tx() as db:
        return public_user(db, auth.change_user(db, uid, active=body.active, password_hash=h))


@project_routes.get("/members")
def members(request: Request):
    with store_of(request).tx(False) as db:
        _, project, role = auth.project_scope(db)
        rows = db.execute(select(User, Member).join(Member, Member.uid == User.id).where(
            Member.project == project.id).order_by(User.name))
        return {"items": [dict(id=u.id, name=u.name, roles=m.roles, version=m.version,
                               active=u.active) for u, m in rows if m.roles or "admin" in role.roles]}


@project_routes.get("/citations/{ref}")
def citation(request: Request, ref: str):
    from .catalog import EXAMPLES
    with store_of(request).tx(False) as db:
        who, project, _ = auth.project_scope(db, "member")
        if project.examples and ref in EXAMPLES:
            title, location, content = EXAMPLES[ref]
            return dict(reference=ref, title=title, location=location, text=content, version="sample-v1")
        from .knowledge_access import open_ref
        return open_ref(db, ref, project.id, who.id)


@project_routes.put("/members/{uid}")
def update_member(request: Request, uid: str, body: Access):
    with store_of(request).tx() as db:
        if uid.startswith("@"):
            auth.project_scope(db, "admin")
            uid = db.scalar(select(User.id).where(User.login == uid[1:].casefold()))
            if not uid:
                raise auth.invisible()
        m = auth.set_member(db, uid, body.roles, body.version)
        return dict(id=m.uid, roles=m.roles, version=m.version)


@project_routes.get("/diagnostics")
def diagnostics(request: Request):
    from .diagnostics import overview
    with store_of(request).tx(False) as db:
        _, project, _ = auth.project_scope(db, "admin")
        return overview(db, project.id)


@project_routes.get("/audit")
def audit_log(request: Request, limit: int = Query(100, ge=1, le=500)):
    with store_of(request).tx(False) as db:
        _, p, _ = auth.project_scope(db, "admin")
        rows = db.scalars(select(Audit).where(Audit.project == p.id).order_by(Audit.created.desc()).limit(limit))
        return {"items": [dict(id=e.id, kind=e.kind, actor=e.actor, created_at=iso(e.created),
                               target=e.resource, trace=e.trace, data=e.info) for e in rows]}


@project_routes.get("/limits")
def get_limits(request: Request):
    with store_of(request).tx(False) as db:
        _, p, _ = auth.project_scope(db, "admin")
        budget = db.get(ProjectBudget, p.id)
        return {k: getattr(budget, k) for k in Limits.model_fields}


@project_routes.put("/limits")
def put_limits(request: Request, body: Limits):
    with store_of(request).tx() as db:
        who, p, _ = auth.project_scope(db, "admin", lock=True)
        budget = db.get(ProjectBudget, p.id, with_for_update=True)
        if budget.version != body.version:
            raise Conflict()
        for key, value in body.model_dump(exclude={"version"}).items():
            setattr(budget, key, value)
        budget.version += 1
        auth.audit(db, who.id, p.id, "limits_changed", p.id, version=budget.version)
        return {"version": budget.version}


@project_routes.get("/usage")
def usage(request: Request, run_id: str | None = None, scope: Literal["me", "project"] = "me"):
    with store_of(request).tx(False) as db:
        who, p, member = auth.project_scope(db, "admin" if scope == "project" else "member")
        query = select(ModelAttempt).where(ModelAttempt.project == p.id)
        personal = select(Run.id).join(Chat, Chat.id == Run.sid).where(
            Chat.project == p.id, Chat.owner_id == who.id)
        if run_id:
            if not db.scalar(personal.where(Run.id == run_id)):
                raise auth.invisible()
            query = query.where(ModelAttempt.run_id == run_id)
        elif scope == "me":
            query = query.where(ModelAttempt.run_id.in_(personal))
        a = ModelAttempt
        aggregate = query.with_only_columns(
            a.kind, func.sum(a.input_tokens), func.sum(a.output_tokens), func.sum(a.cache_read),
            func.count(), func.sum(case((a.metering == "unknown", 1), else_=0)),
            func.sum(case((a.metering != "confirmed", a.reserve), else_=0))
        ).group_by(a.kind)
        fields = ("input_tokens", "output_tokens", "cached_tokens", "attempts", "unknown", "reserved")
        totals = {kind:dict(zip(fields, (int(v or 0) for v in values), strict=True))
                  for kind, *values in db.execute(aggregate)}
        if scope == "project":
            query = query.where(a.metering == "unknown").order_by(a.created, a.id)
        else:
            query = query.order_by(a.created.desc(), a.id)
        rows = list(db.scalars(query.limit(201)))
        return {"totals":totals, "items":[ledger.detail(row) for row in rows[:200]], "has_more":len(rows)>200}


@project_routes.post("/usage/{aid}/reconcile")
def correct_usage(request: Request, aid: str, body: UsageCorrection):
    store = store_of(request)
    with store.tx(False) as db:
        _, p, _ = auth.project_scope(db, "admin")
        attempt = db.get(ModelAttempt, aid)
        if not attempt or attempt.project != p.id or attempt.id != aid:
            raise auth.invisible()
        rid = attempt.run_id
        sid = db.get(Run, rid).sid if rid else None
    with store.tx() as db:
        chat = db.get(Chat, sid, with_for_update=True) if sid else None
        who, p, _ = auth.project_scope(db, "admin")
        row = db.get(ModelAttempt, aid, with_for_update=True)
        if not row or row.project != p.id or (chat and chat.project != p.id):
            raise auth.invisible()
        run = db.get(Run, rid) if rid else None
        if row.metering != "unknown" and row.correction_ref != body.reference:
            raise Conflict("只能补记待核对的用量。")
        if ledger.settle(db, row, body.model_dump(), run, correction=(who.id, body.reference)):
            auth.audit(db, who.id, p.id, "usage_corrected", aid, **body.model_dump())
            if chat:
                record(db, chat, run, "usage_corrected", attempt_id=row.id)
        elif (row.input_tokens, row.output_tokens) != (body.input_tokens, body.output_tokens):
            raise Conflict("该请求已经补记，不能重复更改。")
        return ledger.detail(row)


deployment.include_router(personal)
