"""HTTP and SSE endpoints for local chat and private project workspaces."""
import asyncio
from contextlib import asynccontextmanager
import json
from ipaddress import IPv4Address
from pathlib import Path
import re
from secrets import compare_digest
from uuid import uuid4
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator
from sqlalchemy import text as sql
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from .config import ROOT, Settings
from . import change_api, identity, ingest, knowledge_api, project_api
from .inspector import inspect_session
from .store import Conflict, Store
from .transport import Mailbox, relay
from .worker import serve

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=16000)]
Identifier = Annotated[str, StringConstraints(pattern=r"^[0-9a-f-]{36}$")]
Key = Annotated[str, Header(alias="Idempotency-Key", pattern=r"^[!-~]{1,128}$")]


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Title(Body):
    title: str = Field(default="新对话", min_length=1, max_length=120)


class Message(Body):
    text: Text


class Guidance(Body):
    target_run_id: Identifier
    priority: Literal["now", "next"] = "now"
    text: Text | None = None
    run_id: Identifier | None = None
    version: int | None = Field(None, ge=0)

    @model_validator(mode="after")
    def one_input(self):
        if (self.text is None) == (self.run_id is None) or (self.version is None) != (self.run_id is None):
            raise ValueError("提交正文或一条带版本的排队消息。")
        return self


class Revision(Body):
    version: int = Field(ge=0)


class Resume(Revision):
    review: str | None = Field(None, max_length=256)


class Order(Revision):
    run_ids: list[Identifier] = Field(max_length=128)


class Edit(Revision):
    text: Text


class Stop(Body):
    run_id: Identifier


_LOCAL_HOST = re.compile(r"(?:localhost|127\.0\.0\.1|\[::1\])(?::[0-9]{1,5})?", re.IGNORECASE)


def _docker_gateway(routes=Path("/proc/net/route")):
    """Docker forwards the loopback-only published port from its bridge gateway."""
    try:
        gateways = set()
        for line in routes.read_text(encoding="ascii").splitlines()[1:]:
            fields = line.split()
            if fields[1] == "00000000" and int(fields[3], 16) & 3 == 3:
                ip = IPv4Address(bytes.fromhex(fields[2])[::-1])
                if ip.is_private and not ip.is_unspecified:
                    gateways.add(str(ip))
        if len(gateways) == 1:
            return gateways.pop()
    except (OSError, IndexError, ValueError):
        pass
    raise RuntimeError("无法确定 Docker 网桥地址，请检查本机 Compose 网络配置。")


def create_app(settings=None):
    @asynccontextmanager
    async def lifespan(app):
        cfg = settings or Settings.read()
        app.state.local_peers = {"127.0.0.1", "::1"}
        if cfg.docker_loopback and not cfg.access_token:
            app.state.local_peers.add(_docker_gateway())
        store = app.state.store = Store(cfg)
        mailbox = app.state.mailbox = Mailbox(cfg)
        app.state.inspection_lock = asyncio.Lock()
        tasks = []
        try:
            await asyncio.to_thread(store.initialize)
            if cfg.embedded and not cfg.restore:
                tasks.append(asyncio.create_task(serve(store)))
                if cfg.platform:
                    tasks.append(asyncio.create_task(ingest.serve(store)))
            if cfg.kafka and not cfg.restore and (not cfg.platform or cfg.embedded):
                tasks.append(asyncio.create_task(relay(store)))
            yield
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await mailbox.close()
            store.engine.dispose()

    app = FastAPI(title="Interactive Agent", version="0.1.0", lifespan=lifespan,
                  docs_url=None, redoc_url=None, openapi_url=None)

    def access(request: Request):
        if app.state.store.cfg.platform:
            raise Conflict("此部署需要个人登录和项目路径。", 404)
        token = app.state.store.cfg.access_token
        host = request.headers.get("host", "")
        origin = request.headers.get("origin")
        if (len(request.headers.getlist("host")) != 1
                or len(request.headers.getlist("origin")) > 1
                or request.headers.get("sec-fetch-site") == "cross-site"
                or (origin is not None and origin not in (f"http://{host}", f"https://{host}"))):
            raise HTTPException(403, "仅支持同源访问。")
        if token:
            auth = request.headers.get("authorization", "")
            if not compare_digest(auth.encode(), f"Bearer {token}".encode()):
                raise HTTPException(401, "服务拒绝访问，请检查服务端或代理的访问设置。")
        elif (not request.client or request.client.host not in app.state.local_peers
              or not _LOCAL_HOST.fullmatch(host)):
            raise HTTPException(403, "此工作区仅允许从本机访问。")

    router = APIRouter()

    def error(message, status):
        codes = {401: "sign_in", 403: "forbidden", 404: "not_found", 409: "conflict",
                 422: "invalid", 429: "limited", 503: "unavailable"}
        return JSONResponse({"detail": message, "code": codes.get(status, "request_failed"),
                             "retryable": status in (429, 503), "trace_id": identity.trace_id.get()},
                            status_code=status)

    @app.exception_handler(Conflict)
    async def conflict(_, exc):
        return error(exc.reason, exc.code)

    @app.exception_handler(change_api.ToolError)
    async def tool_error(_, exc):
        return error(str(exc), 409)

    @app.exception_handler(RequestValidationError)
    async def invalid(_, exc):
        return error("请检查请求参数、消息内容和提交编号。", 422)

    @app.exception_handler(IntegrityError)
    async def concurrent(_, exc):
        return error("记录已变化，请刷新后重试。", 409)

    @app.exception_handler(SQLAlchemyError)
    async def unavailable(_, exc):
        return error("暂时无法访问数据存储。", 503)

    @app.middleware("http")
    async def headers(request, call_next):
        trace = str(uuid4())
        token = identity.trace_id.set(trace)
        try:
            length = request.headers.get("content-length", "")
            if (request.url.path.endswith("/knowledge/files") and request.method == "POST"
                    and (not re.fullmatch("[0-9]{1,10}", length) or int(length) > 31*1024*1024)):
                res = error("请提交带有明确长度且不超过 30 MB 的单份资料。", 413)
            elif (app.state.store.cfg.restore and request.method not in ("GET", "HEAD")
                    and request.url.path not in ("/api/v2/auth/login", "/api/v2/auth/logout")):
                res = error("恢复核查中，暂时只读。", 403)
            else:
                res = await call_next(request)
        finally:
            identity.trace_id.reset(token)
        res.headers["X-Trace-ID"] = trace
        res.headers["Content-Security-Policy"] = (
            "default-src 'self'; style-src 'self' 'unsafe-inline'; object-src 'none'; "
            "base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
        )
        res.headers["X-Content-Type-Options"] = "nosniff"
        res.headers["Referrer-Policy"] = "no-referrer"
        res.headers["Cache-Control"] = "no-store"
        return res

    @app.get("/startupz")
    @app.get("/livez")
    async def live():
        return {"status": "ok"}

    @app.get("/readyz")
    @app.get("/api/health")
    def health():
        with app.state.store.engine.connect() as con:
            con.execute(sql("SELECT 1"))
        return {"status": "ok"}

    @router.get("/config")
    def config():
        store = app.state.store
        cfg = store.cfg
        return dict(mode=cfg.mode, model=cfg.model if cfg.mode != "demo" else "离线演练",
                    storage="sqlite" if store.sqlite else "mysql", redis=bool(cfg.redis),
                    kafka=bool(cfg.kafka))

    @router.get("/sessions")
    def chats():
        return {"items": app.state.store.sessions()}

    @router.post("/sessions", status_code=201)
    def create(body: Title = Title()):
        return app.state.store.create(body.title)

    @router.patch("/sessions/{sid}")
    def rename(sid: Identifier, body: Title):
        return app.state.store.rename(sid, body.title)

    @router.get("/sessions/{sid}")
    def snapshot(sid: Identifier):
        return app.state.store.snapshot(sid)

    @router.get("/sessions/{sid}/inspect/{view}")
    async def inspect(sid: Identifier, view: Literal["pods", "sql", "redis", "kafka"]):
        # Diagnostics are on demand. A slow broker must not block normal chat traffic.
        try:
            if view == "kafka":
                lock = app.state.inspection_lock
                if lock.locked():
                    raise HTTPException(429, "正在读取 Kafka，请稍后刷新。")
                async with lock:
                    return await inspect_session(app.state.store, app.state.mailbox, sid, view)
            return await inspect_session(app.state.store, app.state.mailbox, sid, view)
        except (Conflict, HTTPException):
            raise
        except Exception:
            # Provider exceptions can contain private endpoints.
            raise HTTPException(503, "暂时无法读取该数据源。请检查服务状态后刷新。") from None

    @router.get("/sessions/{sid}/queue")
    def queue(sid: Identifier, run_id: Identifier | None = None):
        state = app.state.store.snapshot(sid)
        index = {r["id"]: r for r in state["runs"]}
        if run_id:
            if run_id not in index:
                raise Conflict("消息不存在。", 404)
            return index[run_id]
        return {"version": state["version"], "items": [index[k] for k in state["queue"]]}

    @router.get("/sessions/{sid}/queue/{rid}")
    def detail(sid: Identifier, rid: Identifier):
        return queue(sid, rid)

    async def submit(sid, key, body):
        row = await asyncio.to_thread(app.state.store.submit, sid, key, body.model_dump(exclude_none=True))
        if row["status"] in ("pending", "guiding"):
            await app.state.mailbox.signal(row["worker_id"], row["id"])
        return {**row, "run_id": row["id"], "session_id": sid}

    @router.post("/sessions/{sid}/messages", status_code=202)
    async def send(sid: Identifier, key: Key, body: Message):
        return await submit(sid, key, body)

    @router.post("/sessions/{sid}/guidance", status_code=202)
    async def guide(sid: Identifier, key: Key, body: Guidance):
        return await submit(sid, key, body)

    @router.patch("/sessions/{sid}/queue/{rid}")
    def edit(sid: Identifier, rid: Identifier, body: Edit):
        return app.state.store.edit(sid, body.version, rid=rid, content=body.text)

    @router.delete("/sessions/{sid}/queue/{rid}")
    def withdraw(sid: Identifier, rid: Identifier, version: int = Query(ge=0)):
        return app.state.store.edit(sid, version, rid=rid)

    @router.post("/sessions/{sid}/queue/reorder")
    def reorder(sid: Identifier, body: Order):
        return app.state.store.edit(sid, body.version, order=body.run_ids)

    @router.post("/sessions/{sid}/queue/resume")
    def resume(sid: Identifier, body: Resume):
        return app.state.store.resume(sid, body.version, body.review)

    @router.post("/sessions/{sid}/stop")
    def stop(sid: Identifier, body: Stop):
        return app.state.store.stop(sid, body.run_id)

    @router.get("/sessions/{sid}/events")
    def events(sid: Identifier, after: int = Query(0, ge=0), run_id: Identifier | None = None):
        return {"items": app.state.store.events(sid, after, run_id)}

    @router.get("/sessions/{sid}/stream")
    async def stream(request: Request, sid: Identifier, after: int = Query(0, ge=0),
                     run_id: Identifier | None = None,
                     last_event_id: int = Header(0, ge=0)):
        store = app.state.store
        start = max(after, last_event_id)
        initial = await asyncio.to_thread(store.events, sid, start, run_id)

        async def frames():
            cursor, batch, idle = start, initial, 0
            yield ": connected\n\n"
            while not await request.is_disconnected():
                for entry in batch:
                    cursor = entry["id"]
                    yield f"id: {cursor}\ndata: {json.dumps(entry, ensure_ascii=False)}\n\n"
                if batch:
                    idle = 0
                else:
                    idle += 1
                    if idle % 40 == 0:
                        yield ": heartbeat\n\n"
                    await asyncio.sleep(.25)
                try:
                    batch = await asyncio.to_thread(store.events, sid, cursor, run_id)
                except Conflict:
                    yield 'event: revoked\ndata: {}\n\n'
                    return

        return StreamingResponse(frames(), media_type="text/event-stream",
                                 headers={"X-Accel-Buffering": "no"})

    app.add_api_route("/api/entry", project_api.entry, methods=["GET"])
    app.include_router(router, prefix="/api", dependencies=[Depends(access)])
    app.include_router(project_api.deployment)
    scoped = APIRouter(prefix="/api/v2/projects/{pid}", dependencies=[
        Depends(project_api.authenticated), Depends(project_api.member_only)])
    scoped.include_router(router)
    scoped.include_router(project_api.project_routes)
    scoped.include_router(knowledge_api.router)
    scoped.include_router(change_api.router)
    app.include_router(scoped)
    app.mount("/assets", StaticFiles(directory=ROOT / "frontend"), name="assets")

    @app.get("/")
    def index():
        return FileResponse(ROOT / "frontend/index.html")

    return app


app = create_app()
