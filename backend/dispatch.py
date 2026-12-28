"""One execution lease per chat, with distinct output IDs for steering inputs."""
import time
from uuid import uuid4

from sqlalchemy import select

from .models import Chat, Run
from . import ledger
from .identity import authorized
from .providers import PROVIDER_ERRORS
from .store import Job, LostLease, arrange, db_time, promote, record, waiting


def check(db, c, job):
    if ((c.active, c.claim, c.worker) != (job.rid, job.claim, job.worker)
            or not c.expires or c.expires <= db_time(db)):
        raise LostLease


def history(db, sid, *, new_host=None):
    entries = db.scalars(select(Run).where(
        Run.sid == sid, Run.status.in_(["done", "failed"]), Run.started.is_not(None)
    ).order_by(Run.started.desc(), Run.id).limit(12))
    messages, ancestors, denied = [], set(), set()
    if db.info.get("platform"):
        from .knowledge_access import blocked
        denied = blocked(db, db.get(Chat, sid))
    for row in reversed(list(entries)):
        # Exclude failed requests that never produced any content.
        if row.answer and (row.host or row.id) not in denied:
            ancestors.add(row.host or row.id)
            messages.extend([{"role": "user", "content": row.text},
                             {"role": "assistant", "content": row.answer}])
    if db.info.get("platform") and new_host:
        from .knowledge_access import inherit
        inherit(db, new_host, ancestors)
    return messages


class Dispatcher:
    def __init__(self, store):
        self.store = store
        self.ttl = store.cfg.lease_seconds

    def claim(self, worker):
        if self.store.cfg.restore:
            return None
        # The scan is only a hint. Re-read under the chat lock before deciding.
        with self.store.tx(False) as db:
            sid = db.scalar(select(Chat.id).where(
                Chat.active.is_not(None), Chat.claim.is_(None), Chat.paused.is_(False),
                Chat.project.is_not(None) if self.store.cfg.platform else Chat.project.is_(None),
            ).order_by(Chat.updated, Chat.id).limit(1))
        if not sid:
            return None
        with self.store.locked(sid, internal=True) as (db, c):
            if c.claim or c.paused or not c.active:
                return None
            r = db.get(Run, c.active)
            if not r or r.sid != sid or r.status != "pending" or r.host != r.id:
                return None
            if not authorized(db, c, r):
                self._close(db, c, "cancelled", "原授权已失效，该输入不会执行。")
                return None
            prior = history(db, sid, new_host=r.id)
            c.claim = r.claim = str(uuid4())
            c.worker = r.worker = worker
            c.expires = db_time(db) + self.ttl
            r.status, r.started = "running", time.time()
            cfg = self.store.cfg
            record(db, c, r, "claimed", mode=cfg.mode, cluster=cfg.cluster_id, pod_uid=cfg.pod_uid)
            return Job(sid, r.id, r.claim, worker, r.text, prior, c.project or "", c.owner_id or "")

    def controls(self, job, renew=False):
        with self.store.locked(job.sid, internal=True) as (db, c):
            check(db, c, job)
            if renew:
                c.expires = db_time(db) + self.ttl
            if not authorized(db, c, db.get(Run, job.rid)):
                c.stopping = True
            if c.stopping:
                return [{"stop": True}]
            guides = db.scalars(select(Run).where(
                Run.sid == job.sid, Run.host == job.rid, Run.claim == job.claim,
                Run.worker == job.worker, Run.status == "guiding"
            ).order_by(Run.created, Run.id).limit(1))
            packets = []
            for g in guides:
                if not authorized(db, c, g):
                    g.status, g.error = "cancelled", "引导授权已失效。"
                    record(db, c, g, "cancelled")
                    return []
                if g.dispatched:
                    break  # Only one write may be awaiting acknowledgment.
                # A crash after this commit is ambiguous. Never send this UUID twice.
                g.dispatched = True
                record(db, c, g, "dispatch", priority=g.priority)
                packets.append(dict(run_id=g.id, text=g.text, priority=g.priority))
            return packets

    def emit(self, job, rid, kind, data):
        with self.store.locked(job.sid, internal=True) as (db, c):
            check(db, c, job)
            r = db.get(Run, rid)
            if not r or (r.sid, r.host, r.claim, r.worker) != (c.id, job.rid, job.claim, job.worker):
                raise LostLease
            if kind != "model_finished" and not authorized(db, c, r):
                raise LostLease
            if kind in ledger.KINDS:
                if c.stopping and kind != "model_finished":
                    raise LostLease
                ledger.apply(db, c, r, kind, data)
                return
            if c.stopping:
                return
            if kind == "ready":
                if r.id == c.active and not c.stopping:
                    r.ready = True
            elif kind in ("written", "echo"):
                if r.kind == "guide":
                    r.status = "written" if kind == "written" else "echoed"
                    if kind == "echo":
                        r.started = time.time()
            elif kind == "delta":
                r.answer += data["text"]
            elif kind == "continued":
                if r.input_status:
                    return
                other = db.get(Run, data["by_run_id"])
                if (not other or other.host != job.rid or other.claim != job.claim
                        or other.id == r.id or other.sid != c.id):
                    raise LostLease
                r.continued_by, r.input_status = other.id, "continued"
                if r.kind == "guide":
                    r.status = "done"
            elif kind == "result":
                if r.input_status:
                    return
                # The offline simulator knows exactly which now input stopped its
                # current chunk. Never infer a handover from a provider error.
                if self.store.cfg.mode == "demo" and data.get("interrupted_by"):
                    other = db.get(Run, data["interrupted_by"])
                    if (not other or other.host != job.rid or other.claim != job.claim
                            or other.sid != c.id or other.id == r.id or other.status != "written"
                            or other.priority != "now"):
                        raise LostLease
                    r.continued_by, r.input_status = other.id, "continued"
                    if r.kind == "guide":
                        r.status = "done"
                    record(db, c, r, kind, **data)
                    return
                r.input_status = "failed" if data.get("is_error") else "done"
                for name in ("input_tokens", "output_tokens"):
                    count = data.get(name)
                    if isinstance(count, int) and count >= 0:
                        setattr(r, name, (getattr(r, name) or 0) + count)
                if data.get("is_error"):
                    r.error = PROVIDER_ERRORS.get(data.get("error_code"))
                if r.kind == "guide":
                    r.status = "failed" if data.get("is_error") else "done"
                    if data.get("is_error") and not r.error:
                        r.error = "此段回答未完成，请查看运行记录。"
            elif kind in ("unknown", "rejected"):
                r.status = kind
            else:
                raise ValueError("Unsupported engine event")
            record(db, c, r, kind, **data)

    def finish(self, job, status, error=None):
        with self.store.locked(job.sid, internal=True) as (db, c):
            check(db, c, job)
            if not authorized(db, c, db.get(Run, job.rid)):
                c.stopping = True
            self._close(db, c, "cancelled" if c.stopping else status, error)

    def expire(self):
        with self.store.tx(False) as db:
            now = db_time(db)
            sids = list(db.scalars(select(Chat.id).where(Chat.expires <= now,
                Chat.project.is_not(None) if self.store.cfg.platform else Chat.project.is_(None)).limit(20)))
        for sid in sids:
            with self.store.locked(sid, internal=True) as (db, c):
                if c.active and c.claim and c.expires and c.expires <= now:
                    self._close(db, c, "unknown", "执行器失联，确认原任务已停止后再恢复队列。")

    @staticmethod
    def _close(db, c, status, error):
        r = db.get(Run, c.active)
        ledger.interrupt(db, r)
        if r.input_status == "failed" and status == "done":
            status = "failed"
        if status == "failed" and r.error:
            error = r.error
        r.status, r.ready, r.error = status, False, error
        c.paused = status == "unknown"
        record(db, c, r, status, error=error)
        retry = []
        for g in db.scalars(select(Run).where(
            Run.sid == c.id, Run.kind == "guide", Run.host == r.id, Run.claim == r.claim
        ).order_by(Run.created, Run.id)):
            if g.status in ("done", "failed", "cancelled"):
                continue
            if g.status == "rejected" or not g.dispatched:
                # Proven not written. Preserve its ID and give it the first available turn.
                if status != "cancelled" and authorized(db, c, g):
                    record(db, c, g, "requeued", previous_host=r.id)
                    g.worker = g.claim = g.priority = g.host = g.started = None
                    g.kind, g.status, g.dispatched = "queue", "queued", False
                    retry.append(g)
                    continue
                g.status = "cancelled"
            elif status == "cancelled" and g.status != "unknown":
                g.status = "cancelled"
            elif g.status == "echoed" and status == "failed":
                g.status, g.error = "failed", error
            else:
                g.status, c.paused = "unknown", True
                g.error = "引导结果待核对，不会自动重发。"
            record(db, c, g, g.status, error=g.error)
        c.active = c.claim = c.worker = c.expires = None
        c.stopping = False
        if retry:
            rest = [item for item in waiting(db, c) if item not in retry]
            arrange(db, c, retry + rest)
        if c.paused:
            c.version += 1
            record(db, c, r, "paused")
        else:
            # A repeat finish cannot pass check(): the old claim is gone.
            promote(db, c)
