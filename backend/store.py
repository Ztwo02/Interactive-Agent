"""Session-local transitions. Writers lock the chat before touching its runs."""
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
import json
import time
from uuid import uuid4

from sqlalchemy import create_engine, event, select, text
from sqlalchemy.orm import Session

from .models import Chat, Event, ProjectBudget, Run, Submission


class Conflict(Exception):
    def __init__(self, reason="状态已变化，请刷新后重试。", code=409):
        self.reason, self.code = reason, code
        super().__init__(reason)


class LostLease(Exception):
    pass


@dataclass(frozen=True)
class Job:
    sid: str
    rid: str
    claim: str
    worker: str
    text: str
    history: list
    project: str = ""
    owner: str = ""


def db_time(db):
    if db.bind.dialect.name == "mysql":
        return float(db.scalar(text("SELECT UNIX_TIMESTAMP(CURRENT_TIMESTAMP(6))")))
    return float(db.scalar(text("SELECT (julianday('now') - 2440587.5) * 86400.0")))


def iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).isoformat()


def summary(c):
    return dict(id=c.id, title=c.title, updated_at=iso(c.updated), active_run_id=c.active,
                paused=c.paused, version=c.version, cursor=c.cursor, stopping=c.stopping)


def visible_summary(db, c):
    item = summary(c)
    if db.info.get("platform"):
        from .knowledge_access import blocked
        if blocked(db, c):
            item["title"] = "含受限内容的对话"
    return item


def display(r):
    return dict(id=r.id, kind=r.kind, text=r.text, answer=r.answer, status=r.status,
                priority=r.priority, host_run_id=r.host, worker_id=r.worker, error=r.error,
                continued_by=r.continued_by, position=r.position, input_status=r.input_status,
                input_tokens=r.input_tokens, output_tokens=r.output_tokens, after_run_id=r.after_id,
                can_guide=r.ready, created_at=iso(r.created),
                started_at=iso(r.started) if r.started else None)


def frame(e):
    return dict(id=e.seq, schema_version=e.schema_version, event_id=f"{e.sid}:{e.seq}", session_id=e.sid, run_id=e.rid,
                host_run_id=e.host, worker_id=e.worker, kind=e.kind,
                data=e.data, created_at=iso(e.created))


def record(db, c, r, kind, **data):
    c.updated = time.time()
    c.cursor += 1
    db.add(Event(sid=c.id, seq=c.cursor, rid=r.id if r else None,
                 host=r.host if r else None, worker=r.worker if r else None,
                 kind=kind, data=data, created=c.updated, export_pending=db.info["export"],
                 schema_version=2 if db.info["platform"] else 1))


def waiting(db, c):
    return list(db.scalars(select(Run).where(Run.sid == c.id, Run.status == "queued")
                           .order_by(Run.position, Run.id)))


def version_check(c, version):
    if c.version != version:
        raise Conflict("队列已更新，请检查最新顺序后重试。")


def arrange(db, c, rows):
    for index, row in enumerate(rows, 1):
        row.position, row.after_id = index, c.active
    c.version += 1


def promote(db, c):
    if c.paused or c.active:
        return
    rows = waiting(db, c)
    if rows:
        head = rows.pop(0)
        c.active = head.id
        head.status, head.host, head.after_id, head.position = "pending", head.id, None, None
        record(db, c, head, "promoted")
        arrange(db, c, rows)


class Store:
    def __init__(self, cfg):
        self.cfg = cfg
        self.sqlite = cfg.database.startswith("sqlite")
        options = {"connect_args": {"timeout": 10}} if self.sqlite else {
            "pool_pre_ping": True, "pool_recycle": 1800, "isolation_level": "REPEATABLE READ"
        }
        self.engine = create_engine(cfg.database, **options)
        if not self.sqlite:
            from .data_tls import enforce_database_tls
            enforce_database_tls(self.engine)
        if self.sqlite:
            @event.listens_for(self.engine, "connect")
            def pragmas(connection, _):
                connection.execute("PRAGMA foreign_keys=ON")
                connection.execute("PRAGMA busy_timeout=10000")

    def initialize(self):
        from .migrate import initialize
        initialize(self)

    @contextmanager
    def tx(self, write=True, *, identity_only=False, recovery=False, initializing=False):
        with Session(self.engine, expire_on_commit=False) as db, db.begin():
            db.info.update(export=bool(self.cfg.kafka), platform=self.cfg.platform, cfg=self.cfg)
            if self.sqlite:
                db.execute(text("BEGIN IMMEDIATE" if write else "BEGIN"))
            if write and self.cfg.platform:
                from .accounts import Schema
                # A locking read must not establish a MySQL snapshot before the business row lock.
                schema = select(Schema.frozen).where(Schema.id == 1)
                frozen = db.scalar(schema.with_for_update(read=not (initializing or recovery)))
                if recovery:
                    if not self.cfg.restore or not frozen:
                        raise Conflict("仅能在隔离冻结的恢复库中执行此操作。", 403)
                elif identity_only and frozen is not self.cfg.restore:
                    raise Conflict("恢复状态已经变化，请重新登录。", 403)
                elif not identity_only and (frozen is not False or self.cfg.restore):
                    raise Conflict("恢复核查中，暂时只读。", 403)
            yield db

    @contextmanager
    def locked(self, sid, write=True, *, internal=False):
        with self.tx(write) as db:
            c = db.get(Chat, sid, with_for_update=write)
            if not c or c.id != sid:
                raise Conflict("会话不存在。", 404)
            if self.cfg.platform and not internal:
                from .identity import mine
                mine(db, c)
            yield db, c

    def create(self, title):
        with self.tx() as db:
            c = Chat(id=str(uuid4()), title=title, updated=time.time())
            if self.cfg.platform:
                from .identity import project_scope
                user, project, _ = project_scope(db, "member")
                c.owner_id, c.project = user.id, project.id
            db.add(c)
            db.flush()
            return visible_summary(db, c)

    def rename(self, sid, title):
        with self.locked(sid) as (db, c):
            c.title, c.updated = title, time.time()
            return visible_summary(db, c)

    def sessions(self):
        with self.tx(False) as db:
            qry = select(Chat)
            if self.cfg.platform:
                from .identity import project_scope
                user, project, _ = project_scope(db, "member")
                qry = qry.where(Chat.project == project.id, Chat.owner_id == user.id)
            return [visible_summary(db, c) for c in db.scalars(qry.order_by(Chat.updated.desc()))]

    def snapshot(self, sid):
        with self.locked(sid, False) as (db, c):
            rows = db.scalars(select(Run).where(Run.sid == sid).order_by(Run.created, Run.id))
            items = {r.id: display(r) for r in rows}
            if self.cfg.platform:
                from .models import ModelAttempt, ToolCall
                from .ledger import detail
                owned = select(Run.id).where(Run.sid == sid)
                for a in db.scalars(select(ModelAttempt).where(ModelAttempt.run_id.in_(owned),
                                    ModelAttempt.project == c.project).order_by(ModelAttempt.created)):
                    items[a.run_id].setdefault("attempts", []).append(detail(a))
                for t in db.scalars(select(ToolCall).where(ToolCall.run_id.in_(owned))
                                    .order_by(ToolCall.created)):
                    items[t.run_id].setdefault("tools", []).append(dict(name=t.name, status=t.status,
                        step_id=t.step_id, error=t.error, evidence=t.evidence, duration_ms=t.duration_ms))
                from .knowledge_access import blocked, label_sources, safe_run
                from .change_models import Change, Preview
                from .changes import ACTIONS, effective
                active_changes = select(Change,Preview).join(Preview,Preview.id==Change.preview).where(
                    Change.project==c.project, Change.uid==c.owner_id, Preview.run_id.in_(owned))
                for change, preview in db.execute(active_changes.order_by(Change.created)):
                    state, reason = effective(db, change, preview)
                    items[preview.run_id].setdefault("changes",[]).append(dict(
                        id=change.id,preview=preview.id,revision=change.revision,status=state,
                        target=preview.target,label=ACTIONS[preview.plan["op"]],reason=reason))
                denied = blocked(db, c)
                for item in items.values():
                    safe_run(item, denied)
                label_sources(db, c, items.values())
            return dict(**visible_summary(db, c), runs=list(items.values()), queue=[r.id for r in waiting(db, c)])

    def events(self, sid, after=0, rid=None):
        with self.locked(sid, False) as (db, c):
            if rid and not db.scalar(select(Run.id).where(Run.id == rid, Run.sid == sid)):
                raise Conflict("任务不属于该会话。", 404)
            stmt = select(Event).where(Event.sid == sid, Event.seq > after)
            if rid:
                stmt = stmt.where(Event.rid == rid)
            frames = [frame(e) for e in db.scalars(stmt.order_by(Event.seq).limit(256))]
            if self.cfg.platform and frames:
                from .knowledge_access import blocked, safe_event
                denied = blocked(db, c, {f["host_run_id"] for f in frames if f["host_run_id"]})
                return [safe_event(e, denied) for e in frames]
            return frames

    def submit(self, sid, key, body):
        fingerprint = sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()
        target = body.get("target_run_id")
        with self.locked(sid) as (db, c):
            if self.cfg.platform:
                from .identity import mine
                actor, member = mine(db, c)
                limit = db.get(ProjectBudget, c.project).queue_limit
                key = json.dumps([c.project, actor.id, "guide" if target else "message", key])
            digest = sha256(key.encode()).hexdigest()
            old = db.get(Submission, (sid, digest))
            if old:
                if old.fingerprint != fingerprint:
                    raise Conflict("同一提交编号已用于其他内容。")
                from .knowledge_access import blocked, safe_run
                return safe_run(display(db.get(Run, old.run_id)), blocked(db, c))
            rows = waiting(db, c)
            if target:
                host = db.get(Run, target)
                if self.cfg.platform:
                    from .identity import authorized
                    if not authorized(db, c, host):
                        raise Conflict("原任务的访问权限已变化，不能继续补充。")
                if (c.active != target or not host or not host.ready or c.stopping
                        or c.paused or not c.claim or c.expires <= db_time(db)):
                    raise Conflict("原任务已结束或暂不接受引导，可改为排队。")
                count = db.scalars(select(Run.id).where(Run.claim == c.claim)).all()
                if len(count) > 64:
                    raise Conflict("本轮引导已达上限。")
            if body.get("run_id"):
                version_check(c, body["version"])
                row = next((r for r in rows if r.id == body["run_id"]), None)
                if not row:
                    raise Conflict("这条消息已离开队列。")
                rows.remove(row)
                arrange(db, c, rows)
            else:
                row = Run(id=str(uuid4()), sid=sid, text=body["text"], created=time.time())
                db.add(row)
            if self.cfg.platform:
                row.requested_by = actor.id
                row.auth_version, row.account_version = member.version, actor.version
            db.add(Submission(sid=sid, key_digest=digest, fingerprint=fingerprint, run_id=row.id))
            if target:
                row.kind, row.status, row.host = "guide", "guiding", target
                row.claim, row.worker, row.priority = c.claim, c.worker, body["priority"]
                row.after_id = row.position = None
                row.started = time.time()
                record(db, c, row, "guiding", priority=row.priority)
            elif c.active or c.paused or rows:
                if len(rows) >= (limit if self.cfg.platform else 64):
                    raise Conflict("队列已满，请先处理等待中的任务。", 429 if self.cfg.platform else 409)
                row.kind, row.status = "queue", "queued"
                arrange(db, c, rows + [row])
                record(db, c, row, "queued", position=row.position, after_run_id=row.after_id)
            else:
                if c.cursor == 0 and c.title == "新对话":
                    c.title = " ".join(row.text.split())[:40]
                c.active = row.id
                row.kind, row.status, row.host = "message", "pending", row.id
                record(db, c, row, "pending")
            db.flush()
            return display(row)

    def edit(self, sid, version, *, rid=None, content=None, order=None):
        with self.locked(sid) as (db, c):
            rows = waiting(db, c)
            index = {r.id: r for r in rows}
            if order is None and content is None:
                prior = db.get(Run, rid)
                if prior and prior.sid == sid and prior.status == "cancelled":
                    return visible_summary(db, c)
            version_check(c, version)
            if order is not None:
                if len(order) != len(rows) or set(order) != set(index):
                    raise Conflict("改序必须包含当前队列的每一项。")
                rows = [index[i] for i in order]
                record(db, c, None, "reordered", run_ids=order)
            elif rid not in index:
                raise Conflict("这条消息已经离开队列。")
            elif content is not None:
                index[rid].text = content
                record(db, c, index[rid], "edited")
            else:
                row = index[rid]
                rows.remove(row)
                row.status, row.text, row.position = "cancelled", "", None
                record(db, c, row, "withdrawn")
            arrange(db, c, rows)
            return visible_summary(db, c)

    def resume(self, sid, version, review=None):
        with self.locked(sid) as (db, c):
            version_check(c, version)
            if c.active or not c.paused:
                raise Conflict("当前没有可恢复的暂停队列。")
            if self.cfg.platform:
                from .identity import audit, mine
                user, _ = mine(db, c)
                if not review or not review.strip():
                    raise Conflict("请先核查原任务状态，并记录核查依据。", 422)
                audit(db, user.id, c.project, "queue_review", c.id, note=review[:256])
            c.paused = False
            c.version += 1
            record(db, c, None, "resumed")
            promote(db, c)
            return visible_summary(db, c)

    def stop(self, sid, rid):
        with self.locked(sid) as (db, c):
            if c.active != rid:
                raise Conflict("原任务已结束。")
            r = db.get(Run, rid)
            if not c.claim:
                r.status, c.active = "cancelled", None
                record(db, c, r, "cancelled")
                promote(db, c)
            elif not c.stopping:
                c.stopping, r.ready = True, False
                record(db, c, r, "stopping")
            return visible_summary(db, c)
