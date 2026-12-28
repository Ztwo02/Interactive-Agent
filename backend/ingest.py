"""File ingestion is separate from chat. The only publication point is a fenced SQL transaction."""
from __future__ import annotations

import asyncio
from hashlib import sha256
import json
import logging
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
from uuid import uuid4

from sqlalchemy import select

from . import vectors
from .accounts import Member, User
from .identity import audit
from .knowledge_access import announce, disable, grants, invalidate
from .knowledge_models import Chunk, Document, Ingest, Source, Version
from .parse_file import Refused, MAX_BYTES
from .public_git import Denied, Unavailable, bundle, check_path, unbundle
from .sync_client import fetch_snapshot, settings as sync_settings
from .store import Conflict, Store, iso

log = logging.getLogger(__name__)
MAX_AGE = 30 * 86400
JOB_TTL = 900


def object_dir(store, pid):
    if not re.fullmatch(r"[a-z][a-z0-9-]{0,47}", pid):
        raise Refused("无效的项目编号。")
    return Path(store.cfg.data_dir) / "objects" / pid


def save_object(store, pid, raw):
    digest = sha256(raw).hexdigest()
    folder = object_dir(store, pid)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = folder / digest
    if not path.exists():
        with tempfile.NamedTemporaryFile(dir=folder, delete=False) as f:
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
        os.replace(f.name, path)
    return digest


def read_object(store, pid, digest):
    if not digest or not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise Refused("原件编号不合法。")
    with (object_dir(store, pid) / digest).open("rb") as f:
        content = f.read(MAX_BYTES+1)
    if (not content or len(content) > MAX_BYTES or sha256(content).hexdigest() != digest):
        raise Refused("原件缺失或摘要不一致。")
    return content


def parse(name, data):
    suffix = check_path(name)
    try:
        with tempfile.TemporaryDirectory() as d:
            result = subprocess.run([sys.executable, "-IB", str(Path(__file__).with_name("parse_file.py")),
                                     suffix], input=data, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                    cwd=d, env={"HOME": d, "TMPDIR": d, "LANG": "C.UTF-8"},
                                    timeout=18, check=True)
        doc = json.loads(result.stdout)
        if doc.get("error"):
            raise Refused(doc["error"])
        if not doc.get("chunks"):
            raise Refused("没有有效片段。")
        return doc
    except (subprocess.SubprocessError, json.JSONDecodeError, OSError) as exc:
        raise Refused("解析超时、超出资源限制或文件无效。") from exc


def register(db, user, pid, kind, name, subjects, **info):
    source = Source(id=str(uuid4()), project=pid, creator=user.id, kind=kind, name=name,
                    created=time.time(), **info)
    db.add(source)
    db.flush()
    grants(db, source, subjects)
    audit(db, user.id, pid, "source_registered", source.id, source_kind=kind)
    return source


def schedule(db, source, actor, mode, original=None):
    if not source.enabled or source.active_job:
        raise Conflict("来源已停用或已有任务正在处理。")
    job = Ingest(id=str(uuid4()), source=source.id, actor=actor, mode=mode,
                 created=time.time(), original=original)
    db.add(job)
    source.active_job = job.id
    audit(db, actor, source.project, "index_scheduled", source.id, job=job.id)
    db.flush()
    return job


def show(job):
    return dict(job_id=job.id, source_id=job.source, status=job.status, stage=job.mode,
                revision=job.revision, result=job.result, error=job.error,
                created_at=iso(job.created), finished_at=iso(job.finished) if job.finished else None)


def take(store, remote=False):
    if store.cfg.restore or not store.cfg.platform or (remote and store.cfg.airgap):
        return None
    with store.tx() as db:
        kind = Ingest.mode == "sync" if remote else Ingest.mode != "sync"
        stmt = select(Ingest).where(kind, Ingest.status == "waiting").order_by(
            Ingest.created).limit(1).with_for_update(skip_locked=True)
        job = db.scalar(stmt)
        if not job:
            return None
        job.started, job.status, job.claim = time.time(), "processing", str(uuid4())
        source = db.get(Source, job.source)
        return job, source


def verify(db, task, *, actor=True):
    source = db.get(Source, task.source, with_for_update=True)
    job = db.get(Ingest, task.id, with_for_update=True)
    if (not source or not source.enabled or source.active_job != task.id or not job or
            job.claim != task.claim or job.status != "processing"):
        raise Conflict("索引任务已失效。")
    if actor:
        member = db.get(Member, (source.project, job.actor))
        user = db.get(User, job.actor)
        if not member or "admin" not in member.roles or not user or not user.active:
            raise Refused("创建任务的管理员权限已变更。")
    return source, job


def finish(db, source, job, revision, status, **result):
    now = time.time()
    job.result, job.revision = result, revision
    job.finished, job.status = now, status
    source.last_status = status
    source.active_job = None
    source.revision = revision
    source.discovered = now
    if source.kind == "git":
        source.expires = now + MAX_AGE
    source.version += 1
    audit(db, job.actor, source.project, "index_finished", source.id, job=job.id, status=status,
          revision=revision, **result)


def failed(store, task, exc):
    with store.tx() as db:
        source, job = verify(db, task, actor=False)
        if isinstance(exc, Denied):
            disable(db, source)
            status = "revoked"
        elif isinstance(exc, Unavailable):
            status = "unavailable"
        else:
            status = "failed"
        job.status = source.last_status = status
        job.error = str(exc)[:250] if isinstance(exc, Refused) else "索引处理失败，请核对文件、存储及预算。"
        job.finished, source.active_job = time.time(), None
        audit(db, job.actor, source.project, "index_refused", source.id, status=status, job=job.id)
    if status == "revoked":
        announce(store, task.source)


def recover(store):
    with store.tx(False) as db:
        lost = db.scalars(select(Ingest).where(Ingest.status == "processing",
                           Ingest.started < time.time()-JOB_TTL).limit(8)).all()
    for item in lost:
        try:
            failed(store, item, Refused("处理进程超时或失联，请核对后重新提交。"))
        except Conflict:
            pass


def prepare(store, task, src):
    raw = read_object(store, src.project, task.original)
    if task.mode == "snapshot":
        revision, files = unbundle(src, raw)
    else:
        revision, files = task.original, {src.name: raw}
    if not files and not src.revision:
        raise Refused("目录没有可发布的文档。")
    with store.tx() as db:
        source, job = verify(db, task)
        known = {doc.path: db.get(Version, doc.active) for doc in db.scalars(
            select(Document).where(Document.source == source.id, Document.active.is_not(None)))}
        if source.revision == revision:
            if {k: v.digest for k, v in known.items()} != {
                    k: sha256(raw).hexdigest() for k, raw in files.items()}:
                raise Refused("同一提交的内容摘要不一致。")
            # Replaying an old offline archive must never extend its public verification date.
            last, limit = source.discovered, source.expires
            finish(db, source, job, revision, "unchanged", documents=len(known))
            source.discovered, source.expires = last, limit
            return
        if (source.kind == "git" and db.scalar(select(Ingest.id).where(
                Ingest.source == source.id, Ingest.revision == revision).limit(1))):
            raise Refused("不能回退到已导入的历史提交。")
        # Deletions must take effect even if an unrelated new file fails to parse.
        deleted = set(known) - set(files)
        for name in deleted:
            invalidate(db, db.get(Document, known[name].document))
    if deleted:
        announce(store, task.source)
    prepared, count = {}, 0
    for path, body in files.items():
        digest = save_object(store, src.project, body)
        if path in known and digest == known[path].digest:
            continue
        parsed = parse(path, body)
        count += len(parsed["chunks"])
        if count > 5000:
            raise Refused("单批导入超过 5000 个片段。")
        for part in parsed["chunks"]:
            part["vector"] = vectors.embed(part["heading"]+" "+part["content"], store=store,
                    project=src.project, job_id=task.id, validate=lambda db: verify(db, task))
        prepared[path] = (digest, parsed)
    with store.tx() as db:
        source, job = verify(db, task)
        docs = {d.path: d for d in db.scalars(select(Document).where(Document.source == source.id))}
        removed = len(deleted)
        for name, doc in docs.items():
            if name not in files and doc.active:
                invalidate(db, doc)
                removed += 1
        for name, (digest, parsed) in prepared.items():
            doc = docs.get(name)
            if not doc:
                doc = Document(id=str(uuid4()), source=source.id, path=name,
                               path_hash=sha256(name.encode()).hexdigest())
                db.add(doc)
                db.flush()
            # Reverting a local file to a previously published digest is idempotent.
            prior = db.scalar(select(Version).where(Version.document == doc.id, Version.epoch == doc.epoch,
                                                     Version.revision == revision))
            if prior:
                if prior.digest != digest:
                    raise Refused("文件版本与原件不一致。")
                doc.active = prior.id
                continue
            version = Version(id=str(uuid4()), document=doc.id, epoch=doc.epoch, revision=revision,
                digest=digest, original=digest, parser=parsed["parser"], split=parsed["split"],
                pages=parsed["pages"], sections=len(parsed["chunks"]), created=time.time(),
                embedding=vectors.MODEL if vectors.configured() else None,
                dimensions=vectors.DIM if vectors.configured() else None)
            db.add(version)
            db.flush()
            for n, chunk in enumerate(parsed["chunks"]):
                db.add(Chunk(id=str(uuid4()), version=version.id, seq=n, **chunk))
            doc.active = version.id
        db.flush()
        finish(db, source, job, revision, "published" if files else "empty",
               documents=len(files), changed=len(prepared), removed=removed, indexed=count)
    announce(store, task.source)


def download_ready(store, task, source, result):
    sha, files = result
    digest = save_object(store, source.project, bundle(source, sha, files)) if files is not None else None
    with store.tx() as db:
        live, job = verify(db, task)
        if digest:
            # Hand off untrusted documents to the offline ingestion process.
            job.original, job.mode, job.status = digest, "snapshot", "waiting"
            job.claim = job.started = None
        elif sha == live.revision:
            finish(db, live, job, sha, "unchanged")
        else:
            raise Refused("缺少已确认版本的文档清单。")


async def once(store, *, remote=False):
    pair = await asyncio.to_thread(take, store, remote)
    if not pair:
        return False
    task, source = pair
    try:
        if remote:
            result = await fetch_snapshot(source)
            await asyncio.to_thread(download_ready, store, task, source, result)
        else:
            await asyncio.to_thread(prepare, store, task, source)
    except Exception as exc:
        log.warning("Index job %s stopped (%s)", task.id, type(exc).__name__)
        try:
            await asyncio.to_thread(failed, store, task, exc)
        except Conflict:
            pass
    return True


async def serve(store, *, remote=False, stop=None):
    if not store.cfg.platform or store.cfg.restore or (remote and store.cfg.airgap):
        raise RuntimeError("当前部署不允许启动该同步或索引进程。")
    if remote:
        sync_settings()
    sweep = 0
    while not (stop and stop.is_set()):
        try:
            if time.monotonic() > sweep:
                await asyncio.to_thread(recover, store)
                sweep = time.monotonic()+30
            if stop and stop.is_set():
                return
            if not await once(store, remote=remote):
                await asyncio.sleep(2 if remote else .75)
        except Exception as exc:
            log.warning("Indexing suspended (%s)", type(exc).__name__)
            await asyncio.sleep(3)


async def main():
    import argparse
    from .config import Settings
    from .lifecycle import supervise
    p = argparse.ArgumentParser()
    p.add_argument("--public-sync", action="store_true")
    args = p.parse_args()
    store = Store(Settings.read())
    try:
        store.initialize()
        await supervise(store, lambda stop: serve(store, remote=args.public_sync, stop=stop))
    finally:
        store.engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
