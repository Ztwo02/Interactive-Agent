"""Project libraries, anonymous public snapshots and explicit presentation preferences."""
from __future__ import annotations

import asyncio
from pathlib import PurePosixPath
import time
from typing import Literal
from uuid import uuid4

from fastapi import APIRouter, File, Form, Query, Request, UploadFile
from pydantic import Field, model_validator
from sqlalchemy import select, update

from . import identity as auth
from . import ingest
from .catalog import EXAMPLES
from .knowledge_access import PREFERENCES, announce, disable, grants, open_ref, preferences, stamp
from .knowledge_models import Chunk, Document, Grant, Ingest, Preference, Source, Version
from .parse_file import MAX_BYTES, Refused
from .project_api import Body, Key, Name, store_of
from .public_git import allowed, check_path
from .store import Conflict, iso

router = APIRouter()


class Repository(Body):
    repository: str = Field(max_length=160)
    branch: str = Field(default="main", max_length=120)
    directory: str = Field(default="docs", max_length=240)
    name: Name
    members: list[str] = Field(default_factory=lambda: ["*"], max_length=256)


class Revision(Body):
    version: int = Field(ge=1, strict=True)


class Share(Revision):
    members: list[str] = Field(max_length=256)


class Remove(Revision):
    enabled: Literal[False]


class PreferenceBody(Body):
    name: Literal["length", "format", "language"]
    value: str = Field(max_length=64)
    days: int = Field(default=90, ge=1, le=365, strict=True)

    @model_validator(mode="after")
    def valid(self):
        if self.value not in PREFERENCES[self.name]:
            raise ValueError("请从允许的表达偏好中选择。")
        return self


class EditPreference(PreferenceBody, Revision):
    pass


class Search(Body):
    query: str = Field(min_length=1, max_length=512)


def source_of(db, pid, source_id, version=None, lock=True):
    s = db.get(Source, source_id, with_for_update=lock)
    if not s or s.project != pid or s.id != source_id:
        raise auth.invisible()
    if version is not None and s.version != version:
        raise Conflict("资料版本已变化，请刷新后重试。")
    return s


def _details(db, s, who, role, with_docs=True):
    admin = "admin" in role.roles
    access = "member" in role.roles and bool(stamp(db, s, role.project, who.id))
    if not admin and not access:
        return None
    docs = []
    if with_docs and access:
        for doc, v in db.execute(select(Document, Version).join(Version, Version.id == Document.active)
                                 .where(Document.source == s.id).order_by(Document.path)):
            docs.append(dict(id=doc.id, path=doc.path, version=v.revision, digest=v.digest, pages=v.pages,
                        sections=v.sections, parser=v.parser, embedding=v.embedding, dimensions=v.dimensions))
    status = "expired" if s.enabled and s.expires and s.expires <= time.time() else s.last_status
    row = dict(id=s.id, name=s.name, base_id=s.id, kind=s.kind, status=status, readable=access,
               version=s.version, revision=s.revision, enabled=s.enabled, documents=docs,
               repository=s.repository, branch=s.branch, directory=s.directory,
               checked_at=iso(s.discovered) if s.discovered else None, expires_at=iso(s.expires) if s.expires else None)
    if admin:
        job = db.scalar(select(Ingest).where(Ingest.source == s.id).order_by(Ingest.created.desc()).limit(1))
        row["job"] = ingest.show(job) if job else None
        row["members"] = list(db.scalars(select(Grant.subject).where(Grant.source == s.id)))
    return row


@router.get("/knowledge/sources")
def list_sources(request: Request):
    store = store_of(request)
    with store.tx(False) as db:
        who, p, role = auth.project_scope(db)
        if not {"member", "admin"}.intersection(role.roles):
            raise auth.invisible()
        rows = [_details(db, s, who, role) for s in db.scalars(select(Source).where(
            Source.project == p.id).order_by(Source.created.desc()))]
        return dict(items=[x for x in rows if x], isolated=store.cfg.airgap,
                    samples=[dict(reference=k, title=v[0], location=v[1]) for k, v in EXAMPLES.items()]
                    if p.examples and "member" in role.roles else [])


@router.post("/knowledge/sources", status_code=201)
def new_source(request: Request, body: Repository, key: Key):
    store = store_of(request)
    with store.tx() as db:
        who, p, role = auth.project_scope(db, "admin", lock=True)
        try:
            allowed(body.repository, body.branch, body.directory)
        except Refused as e:
            raise Conflict(str(e), 422) from None
        prior, save = auth.mutation(db, "git_source", key, body.model_dump())
        if prior:
            return _details(db, source_of(db, p.id, prior), who, role)
        if db.scalar(select(Source.id).where(Source.project == p.id, Source.enabled.is_(True),
                    Source.repository == body.repository, Source.branch == body.branch,
                    Source.directory == body.directory)):
            raise Conflict("该目录已经登记，请从已有来源同步。")
        s = ingest.register(db, who, p.id, "git", body.name, body.members, repository=body.repository,
                            branch=body.branch, directory=body.directory)
        save(s.id)
        return _details(db, s, who, role)


@router.post("/knowledge/sources/{source_id}/sync", status_code=202)
def sync(request: Request, source_id: str, body: Revision, key: Key):
    store = store_of(request)
    with store.tx() as db:
        who, p, _ = auth.project_scope(db, "admin", lock=True)
        if store.cfg.airgap:
            raise Conflict("隔离部署只接收经过审核的公开仓库快照。", 403)
        prior, save = auth.mutation(db, "public_sync", key, body.model_dump(), resource=source_id)
        if prior:
            return ingest.show(db.get(Ingest, prior))
        s = source_of(db, p.id, source_id, body.version)
        if s.kind != "git":
            raise Conflict("该文件来源不能执行公开同步。")
        job = ingest.schedule(db, s, who.id, "sync")
        save(job.id)
        return ingest.show(job)


def upload(store, name, raw, key, source_id, version, private):
    with store.tx(False) as db:
        who, p, role = auth.project_scope(db, "admin")
        if source_id:
            source_of(db, p.id, source_id, lock=False)
    digest = ingest.save_object(store, p.id, raw)
    with store.tx() as db:
        who, p, role = auth.project_scope(db, "admin", lock=True)
        prior, save = auth.mutation(db, "file", key, [name, digest, source_id, version, private])
        if prior:
            return ingest.show(db.get(Ingest, prior))
        try:
            if not source_id:
                check_path(name)
                if "/" in name:
                    raise Refused("请选择单独文件。")
                if db.scalar(select(Source.id).where(Source.project == p.id, Source.name == name,
                                                     Source.enabled.is_(True), Source.kind == "file")):
                    raise Conflict("同名资料已存在，请在该来源上传新版。")
                s = ingest.register(db, who, p.id, "file", name, [who.id] if private else ["*"])
            else:
                if version is None:
                    raise Conflict("更新需要指定资料版本。", 422)
                s = source_of(db, p.id, source_id, version)
                if s.kind == "file" and check_path(s.name) != check_path(name):
                    raise Refused("文件类型不一致，请新建来源。")
                if s.kind == "git" and PurePosixPath(name).suffix.lower() != ".zip":
                    raise Refused("请选择带有 manifest.json 的公开仓库快照。")
        except Refused as exc:
            raise Conflict(str(exc), 422) from None
        job = ingest.schedule(db, s, who.id, "file" if s.kind == "file" else "snapshot", digest)
        save(job.id)
        return ingest.show(job)


@router.post("/knowledge/files", status_code=202)
async def files(request: Request, key: Key, file: UploadFile = File(...),
                source_id: str | None = Form(None), version: int | None = Form(None, ge=1),
                private: bool = Form(False)):
    if not file.filename or len(file.filename) > 250 or "/" in file.filename or "\\" in file.filename:
        raise Conflict("请选择有效文件名。", 422)
    raw = await file.read(MAX_BYTES+1)
    if len(raw) > MAX_BYTES:
        raise Conflict("每份资料不得超过 30 MB。", 413)
    if not raw:
        raise Conflict("文件为空。", 422)
    return await asyncio.to_thread(upload, store_of(request), file.filename, raw, key, source_id, version, private)


@router.get("/knowledge/jobs/{job_id}")
def job_detail(request: Request, job_id: str):
    with store_of(request).tx(False) as db:
        _, p, _ = auth.project_scope(db, "admin")
        job = db.get(Ingest, job_id)
        if not job or job.id != job_id:
            raise auth.invisible()
        source_of(db, p.id, job.source, lock=False)
        return ingest.show(job)


@router.get("/knowledge/documents/{doc_id}")
def document(request: Request, doc_id: str, start: int = Query(0, ge=0), size: int = Query(20, ge=1, le=50)):
    with store_of(request).tx(False) as db:
        who, p, _ = auth.project_scope(db, "member")
        doc = db.get(Document, doc_id)
        if (not doc or doc.id != doc_id or not doc.active
                or not stamp(db, db.get(Source, doc.source), p.id, who.id)):
            raise auth.invisible()
        rows = db.scalars(select(Chunk.id).where(Chunk.version == doc.active,
                          Chunk.seq >= start).order_by(Chunk.seq).limit(size))
        return dict(items=[open_ref(db, ref, p.id, who.id, current=True) for ref in rows],
                    total=db.get(Version, doc.active).sections)


@router.patch("/knowledge/sources/{source_id}")
def revoke(request: Request, source_id: str, body: Remove):
    store = store_of(request)
    with store.tx() as db:
        who, p, _ = auth.project_scope(db, "admin", lock=True)
        s = source_of(db, p.id, source_id, body.version)
        if not s.enabled:
            raise Conflict("此来源已停用。")
        if s.active_job:
            db.execute(update(Ingest).where(Ingest.id == s.active_job).values(
                status="revoked", finished=time.time(), error="来源已被管理员停用。"))
        disable(db, s)
        auth.audit(db, who.id, p.id, "source_revoked", s.id)
    announce(store, source_id)
    return {"ok": True}


@router.put("/knowledge/bases/{source_id}/grants")
def share(request: Request, source_id: str, body: Share):
    store = store_of(request)
    with store.tx() as db:
        who, p, _ = auth.project_scope(db, "admin", lock=True)
        s = source_of(db, p.id, source_id, body.version)
        if not s.enabled:
            raise Conflict("此来源已停用。")
        grants(db, s, body.members)
        s.version += 1
        version = s.version
        auth.audit(db, who.id, p.id, "grants_changed", s.id, version=version, count=len(body.members))
    announce(store, source_id)
    return {"version": version}


@router.post("/knowledge/search")
def search(request: Request, body: Search):
    from .retrieval import find
    store = store_of(request)
    with store.tx(False) as db:
        who, p, _ = auth.project_scope(db, "member")
        pid, uid = p.id, who.id
    return find(store, pid, uid, body.query)


def memory(m):
    return dict(id=m.id, name=m.name, value=m.value, label=PREFERENCES[m.name][m.value],
                version=m.version, expires_at=iso(m.expires))


@router.get("/memories")
def mine(request: Request):
    with store_of(request).tx(False) as db:
        who, p, _ = auth.project_scope(db, "member")
        return {"items": [memory(x) for x in preferences(db, p.id, who.id)], "choices": PREFERENCES}


def save_memory(db, who, p, body, item=None):
    if not item:
        item = db.scalar(select(Preference).where(Preference.project == p.id, Preference.uid == who.id,
                                                 Preference.name == body.name).with_for_update())
        if item and item.expires > time.time():
            raise Conflict("已存在同类偏好，请编辑原选项。")
        if not item:
            item = Preference(id=str(uuid4()), project=p.id, uid=who.id, name=body.name, version=0)
            db.add(item)
    if item.name != body.name:
        raise Conflict("不能更改偏好类型。")
    item.value = body.value
    item.expires = time.time() + body.days*86400
    item.version += 1
    auth.audit(db, who.id, p.id, "preference_saved", item.id, version=item.version)
    return memory(item)


def owned(db, pid, uid, mid, version):
    m = db.get(Preference, mid, with_for_update=True)
    if not m or (m.project, m.uid, m.id) != (pid, uid, mid):
        raise auth.invisible()
    if m.version != version:
        raise Conflict("偏好已变化，请刷新后重试。")
    return m


@router.post("/memories", status_code=201)
def create_memory(request: Request, body: PreferenceBody):
    with store_of(request).tx() as db:
        who, p, _ = auth.project_scope(db, "member", lock=True)
        return save_memory(db, who, p, body)


@router.patch("/memories/{mid}")
def edit_memory(request: Request, mid: str, body: EditPreference):
    with store_of(request).tx() as db:
        who, p, _ = auth.project_scope(db, "member", lock=True)
        return save_memory(db, who, p, body, owned(db, p.id, who.id, mid, body.version))


@router.delete("/memories/{mid}")
def forget(request: Request, mid: str, version: int = Query(ge=1)):
    with store_of(request).tx() as db:
        who, p, _ = auth.project_scope(db, "member", lock=True)
        db.delete(owned(db, p.id, who.id, mid, version))
        auth.audit(db, who.id, p.id, "preference_deleted", mid)
        return {"ok": True}
