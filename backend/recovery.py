"""Portable project backups. Restore into a fresh isolated database, frozen until reconciled."""
from __future__ import annotations

import argparse
from dataclasses import replace
from hashlib import file_digest, sha256
import json
import os
from pathlib import Path
import re
import time
from uuid import uuid4

from sqlalchemy import delete, func, inspect, select

from . import changes, identity, ingest, ledger, migrate, vectors
from .accounts import Audit, Login, Schema, Throttle
from .change_models import Attempt, Change, Execution, ResourceGuard
from .config import Settings
from .dispatch import Dispatcher
from .knowledge_models import Chunk, Document, Ingest, Source, Version
from .models import Base, Chat, Event, ModelAttempt, ProjectBudget
from .store import Store, db_time, iso

FORMAT = "ia-portable-1"
EXCLUDED = {Login.__tablename__, Throttle.__tablename__, Schema.__tablename__}
ACTOR = "recovery-operator"


def tables():
    return [t for t in Base.metadata.sorted_tables if t.name not in EXCLUDED]


def write_new(file, content):
    with file.open("xb") as stream:
        os.fchmod(stream.fileno(), 0o600)
        stream.write(content)
        stream.flush()
        os.fsync(stream.fileno())


def fingerprint(file):
    if file.is_symlink() or not file.is_file():
        raise ValueError("缺少备份文件或引用了链接。")
    with file.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def encode(data):
    return (json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":"))+"\n").encode()


def published():
    return (select(Source.project, Version.original)
            .join(Document, Source.id == Document.source).join(Version, Document.id == Version.document)
            .where(Source.enabled.is_(True), Document.active.is_not(None), Document.epoch == Version.epoch)
            .distinct())


def backup(store, folder):
    """One repeatable SQL snapshot plus immutable, content-addressed originals."""
    if not store.cfg.platform or store.cfg.restore:
        raise ValueError("请选择原项目库。")
    store.initialize()
    folder.mkdir(mode=0o700, exist_ok=False)
    target = Store(replace(store.cfg, data_dir=str(folder)))
    try:
        with store.tx(False) as db:
            state = db.get(Schema, 1)
            point = db_time(db)
            if not state.initialized or state.frozen or migrate.validate(db.connection()):
                raise ValueError("源库未初始化、已冻结或数据不一致。")
            versions = dict(schema=state.version, model=store.cfg.model, embedding=vectors.MODEL,
                            workspace=store.cfg.workspace, id=str(uuid4()), snapshot=point, format=FORMAT)
            counts = {}
            file = folder/"records.jsonl"
            with file.open("xb") as out:
                os.fchmod(out.fileno(), 0o600)
                for table in tables():
                    counts[table.name] = 0
                    for row in db.execute(select(table).execution_options(yield_per=256)).mappings():
                        record = dict(row)
                        if table.name == Chunk.__tablename__:
                            record["vector"] = None
                        out.write(encode([table.name,record]))
                        counts[table.name] += 1
                out.flush()
                os.fsync(out.fileno())
            originals = 0
            for pid, digest in db.execute(published()):
                ingest.save_object(target, pid, ingest.read_object(store, pid, digest))
                originals += 1
            manifest = dict(**versions, tables=counts, records=fingerprint(file), originals=originals)
            write_new(folder/"manifest.json", encode(manifest))
            return dict(id=versions["id"], snapshot=iso(point), counts=counts, originals=originals,
                        manifest_sha256=fingerprint(folder/"manifest.json"))
    finally:
        target.engine.dispose()


def load_records(db, root, manifest):
    by_name = {t.name:t for t in tables()}
    counts = {t:0 for t in by_name}
    previous, batch = None, []
    with (root/"records.jsonl").open("rb") as source:
        for raw in source:
            name, row = json.loads(raw)
            if (name not in by_name or not isinstance(row, dict)
                    or set(row) != set(by_name[name].columns.keys())):
                raise ValueError("备份数据与本版结构不符。")
            if batch and (name != previous or len(batch) >= 50):
                db.execute(by_name[previous].insert(),batch)
                batch = []
            counts[name] += 1
            batch.append(row)
            previous = name
        if batch:
            db.execute(by_name[previous].insert(),batch)
    if counts != manifest["tables"] or migrate.validate(db.connection()):
        raise ValueError("记录数或引用关系与备份不一致。")


def quarantine(db, state, meta):
    """Invalidate every old actor. A lost receipt must never be turned into a fresh intent."""
    now = db_time(db)
    for chat in db.scalars(select(Chat).where(Chat.active.is_not(None), Chat.project.is_not(None))):
        Dispatcher._close(db, chat, "unknown", "隔离恢复，已暂停队列，请先核对原任务。")
    for job in db.scalars(select(Ingest).where(Ingest.status.in_(["waiting","processing"]))):
        src = db.get(Source, job.source)
        if src and src.active_job == job.id:
            src.active_job = None
            src.last_status = "failed"
        job.status, job.finished, job.claim = "failed", now, None
        job.error = "恢复时中断，需要重新核对资料并导入。"
    for attempt in db.scalars(select(ModelAttempt).where(ModelAttempt.metering == "reserved")):
        ledger.settle(db, attempt, {"outcome":"unknown"})
    for change in db.scalars(select(Change).where(Change.status.in_(changes.BUSY | changes.WITHDRAWABLE))):
        old = change.status
        change.updated = now
        change.status, change.reason = "stale", "从备份恢复后需重新核对现场并申请。"
        if old in changes.BUSY:
            ex = db.scalar(select(Execution).where(Execution.change == change.id,
                                                   Execution.revision == change.revision))
            if not ex:
                raise ValueError("存在未能关联的执行任务。")
            guard = db.scalar(select(ResourceGuard).where(ResourceGuard.execution == ex.id))
            if not guard:
                raise ValueError("执行任务缺少资源锁。")
            ex.claim, ex.updated = str(uuid4()), now
            if db.get(Attempt, ex.id):
                change.status = "uncertain"
                change.reason = "恢复库中发现已登记的执行意图，需核查集群回执。"
            elif old == "checking":
                guard.execution = None
            else:
                raise ValueError("提交状态缺少写入意图。")
            ex.status = change.status
        # Add local audit only. Do not manufacture a new external delivery from a restored event.
        identity.audit(db, ACTOR, change.project, "change_quarantined", change.id,
                       previous=old, status=change.status, revision=change.revision, snapshot=meta["id"])
    state.initialized = True
    identity.audit(db, ACTOR, None, "restored_frozen", meta["id"], point=meta["snapshot"],
                   model=meta["model"], workspace=meta["workspace"], schema=meta["schema"])
    db.flush()


def restore(store, root, *, expected):
    if not store.cfg.restore or not store.cfg.platform:
        raise ValueError("目标需显式启用 IA_RESTORE=1 和项目模式。")
    if not expected or fingerprint(root/"manifest.json") != expected:
        raise ValueError("备份清单与独立保存的摘要不符。")
    meta = json.loads((root/"manifest.json").read_bytes())
    if (meta["format"] != FORMAT or meta["schema"] != migrate.VERSION
            or meta["records"] != fingerprint(root/"records.jsonl")):
        raise ValueError("版本不匹配或备份内容有变化。")
    if inspect(store.engine).get_table_names() or (Path(store.cfg.data_dir)/"objects").exists():
        raise ValueError("恢复仅接受全新空库和独立原件目录。")
    # The marker must survive an interrupted load even though MySQL DDL commits independently.
    with store.engine.begin() as con:
        Schema.__table__.create(con)
        con.execute(Schema.__table__.insert().values(id=1, version=migrate.VERSION, platform=True,
                                                     frozen=True, initialized=False))
    Base.metadata.create_all(store.engine)
    source = Store(replace(store.cfg, data_dir=str(root)))
    try:
        with store.tx(recovery=True) as db:
            load_records(db, root, meta)
            count = 0
            for pid, digest in db.execute(published()):
                obj = ingest.object_dir(source,pid)
                if obj.is_symlink() or obj.parent.is_symlink() or (obj/digest).is_symlink():
                    raise ValueError("不能从链接还原原件。")
                ingest.save_object(store,pid,ingest.read_object(source,pid,digest))
                count += 1
            if count != meta["originals"]:
                raise ValueError("原件数量不一致。")
            quarantine(db, db.get(Schema,1), meta)
    finally:
        source.engine.dispose()
    return review(store)


def marker(db):
    state = db.get(Schema,1)
    last = db.scalar(select(Audit).where(Audit.kind == "restored_frozen")
                     .order_by(Audit.created.desc()).limit(1))
    if not state or not state.frozen or not state.initialized or not last:
        raise ValueError("没有可核对的已冻结恢复任务。")
    return last


def rebuild(store):
    """Recreate active search chunks from originals. Never reactivate removed versions or grants."""
    started = time.monotonic()
    with store.tx(recovery=True) as db:
        frozen = marker(db)
        done = db.scalar(select(Audit).where(Audit.kind == "index_rebuilt", Audit.resource == frozen.resource))
        if done:
            return done.info
        # Only one offline operator may run rebuild. Preserve interrupted inference as unknown.
        for job in db.scalars(select(Ingest).where(Ingest.mode == "rebuild", Ingest.status == "processing")):
            for attempt in db.scalars(select(ModelAttempt).where(
                    ModelAttempt.job_id == job.id, ModelAttempt.metering == "reserved")):
                ledger.settle(db, attempt, {"outcome":"unknown"})
            job.status, job.finished = "failed", db_time(db)
            job.error = "索引重建中断，原有计量记录已保留。"
        records = list(db.execute(select(Source, Document, Version)
            .join(Document, Document.source == Source.id).join(Version, Document.active == Version.id)
            .where(Source.enabled.is_(True), Document.epoch == Version.epoch, Version.document == Document.id)))
        previous = {row.resource for row in db.scalars(select(Audit).where(Audit.kind == "version_rebuilt"))
                    if row.info.get("snapshot") == frozen.resource}
    count = embeds = 0
    for source, doc, version in records:
        if version.id in previous:
            continue
        raw = ingest.read_object(store, source.project, version.original)
        parsed = ingest.parse(doc.path, raw)
        if (parsed["parser"] != version.parser or parsed["split"] != version.split
                or len(parsed["chunks"]) != version.sections or version.digest != version.original):
            raise ValueError("原件与片段版本不一致，请使用备份对应的解析器。")
        if version.embedding and (not vectors.configured() or version.embedding != vectors.MODEL
                                  or version.dimensions != vectors.DIM):
            raise ValueError("检索模型缺失或版本不符，请先还原相同的向量模型。")
        job_id = str(uuid4())
        if version.embedding:
            with store.tx(recovery=True) as db:
                db.add(Ingest(id=job_id, source=source.id, mode="rebuild", actor=ACTOR, status="processing",
                              original=version.original, created=time.time(), started=time.time()))
        for part in parsed["chunks"]:
            part["vector"] = None
            if version.embedding:
                part["vector"] = vectors.embed(part["heading"]+" "+part["content"], store=store,
                    project=source.project, job_id=job_id, recovery=True)
                embeds += 1
        with store.tx(recovery=True) as db:
            rows = list(db.scalars(select(Chunk).where(Chunk.version == version.id).order_by(Chunk.seq)))
            if len(rows) != version.sections:
                raise ValueError("引用标识不全，请重新还原。")
            for ix, (row, part) in enumerate(zip(rows, parsed["chunks"], strict=True)):
                if row.seq != ix or (row.location, row.heading, row.content) != (
                        part["location"], part["heading"], part["content"]):
                    raise ValueError("原件和旧引用无法逐段核对。")
                row.vector = part["vector"]
                count += 1
            if version.embedding:
                job = db.get(Ingest,job_id)
                job.status, job.finished = "rebuilt", time.time()
            identity.audit(db, ACTOR, source.project, "version_rebuilt", version.id,
                           snapshot=frozen.resource, sections=len(rows))
    result = dict(documents=len(records), rebuilt_chunks=count, embeddings=embeds,
                  elapsed_seconds=round(time.monotonic()-started,3))
    with store.tx(recovery=True) as db:
        identity.audit(db, ACTOR, None, "index_rebuilt", frozen.resource, **result)
    return result


def checklist(db):
    snapshot = marker(db)
    if migrate.validate(db.connection()):
        raise ValueError("事件或任务关联未通过检查。")
    pending = list(db.scalars(select(Change.id).where(Change.status == "stale").order_by(Change.id)))
    held = list(db.scalars(select(ResourceGuard.execution).where(ResourceGuard.execution.is_not(None))
                           .order_by(ResourceGuard.execution)))
    uncertain = list(db.scalars(select(Execution.id).where(Execution.status == "uncertain").order_by(Execution.id)))
    if (held != uncertain or db.scalar(select(Change.id).where(Change.status.in_(
            (changes.BUSY - {"uncertain"}) | changes.WITHDRAWABLE)).limit(1))
            or db.scalar(select(Chat.id).where(Chat.project.is_not(None),Chat.active.is_not(None)).limit(1))
            or db.scalar(select(ProjectBudget.project).where(ProjectBudget.running != 0).limit(1))):
        raise ValueError("存在未隔离的任务、资源锁或额度，不能解除冻结。")
    for eid in held:
        ex = db.get(Execution,eid)
        if not db.get(Attempt,eid) or db.get(Change,ex.change).status != "uncertain":
            raise ValueError("写意图与申请不匹配。")
    index = db.scalar(select(Audit).where(Audit.kind=="index_rebuilt",Audit.resource==snapshot.resource))
    evidence = dict(snapshot=snapshot.resource, restored_at=iso(snapshot.created), point=iso(snapshot.info["point"]),
                    model=snapshot.info["model"], frozen=True, index=index.info if index else None,
                    stale_changes=pending, held_executions=held,
                    paused_sessions=list(db.scalars(select(Chat.id).where(Chat.paused.is_(True)).order_by(Chat.id))),
                    unknown_usage=list(db.scalars(select(ModelAttempt.id).where(
                        ModelAttempt.metering == "unknown").order_by(ModelAttempt.id))),
                    unpublished_events=db.scalar(select(func.count()).select_from(Event).where(
                        Event.export_pending.is_(True))))
    return dict(**evidence, review_sha256=sha256(encode(evidence)).hexdigest())


def review(store):
    if not store.cfg.restore:
        raise ValueError("核对仅在恢复模式开放。")
    with store.tx(False) as db:
        return checklist(db)


def release(store, *, expected, ticket):
    """Local administrative step. Never releases individual resource locks or resumed queues."""
    if not re.fullmatch(r"[a-zA-Z0-9._-]{3,96}", ticket or ""):
        raise ValueError("需要外部核对记录编号。")
    with store.tx(recovery=True) as db:
        evidence = checklist(db)
        if not evidence["index"] or evidence["review_sha256"] != expected:
            raise ValueError("请先重建索引并核对本次恢复报告。")
        db.execute(delete(Login))
        db.get(Schema, 1).frozen = False
        identity.audit(db, ACTOR, None, "restore_released", evidence["snapshot"],
                       ticket=ticket, review=expected, held=evidence["held_executions"])
        return {"released":True,"held_executions":evidence["held_executions"]}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    actions=parser.add_subparsers(required=True, dest="action")
    actions.add_parser("backup").add_argument("directory",type=Path)
    load=actions.add_parser("restore")
    load.add_argument("directory",type=Path)
    load.add_argument("--manifest-sha256",required=True)
    actions.add_parser("rebuild")
    actions.add_parser("review")
    grant=actions.add_parser("release")
    grant.add_argument("--review-sha256",required=True)
    grant.add_argument("--ticket",required=True)
    opts=parser.parse_args()
    store=Store(Settings.read())
    try:
        if opts.action=="backup":
            result=backup(store,opts.directory)
        elif opts.action=="restore":
            result=restore(store,opts.directory,expected=opts.manifest_sha256)
        elif opts.action=="rebuild":
            result=rebuild(store)
        elif opts.action=="review":
            result=review(store)
        else:
            result=release(store,expected=opts.review_sha256,ticket=opts.ticket)
        print(json.dumps(result,ensure_ascii=False,indent=2))
    finally:
        store.engine.dispose()


if __name__=="__main__":
    main()
