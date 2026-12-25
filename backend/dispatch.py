"""One execution lease per chat, with distinct output IDs for steering inputs."""
import time
from uuid import uuid4

from sqlalchemy import select

from .models import Chat, Run
from .providers import PROVIDER_ERRORS
from .store import Job, LostLease, arrange, promote, record, waiting


def check(c, job):
    if (c.active, c.claim, c.worker) != (job.rid, job.claim, job.worker) or c.expires <= time.time():
        raise LostLease


def history(db, sid):
    entries = db.scalars(select(Run).where(
        Run.sid == sid, Run.status.in_(["done", "failed"]), Run.started.is_not(None)
    ).order_by(Run.started.desc(), Run.id).limit(12))
    messages = []
    for row in reversed(list(entries)):
        # Exclude failed requests that never produced any content.
        if row.answer:
            messages.extend([{"role": "user", "content": row.text},
                             {"role": "assistant", "content": row.answer}])
    return messages


class Dispatcher:
    def __init__(self, store):
        self.store = store
        self.ttl = store.cfg.lease_seconds

    def claim(self, worker):
        # The scan is only a hint. Re-read under the chat lock before deciding.
        with self.store.tx(False) as db:
            sid = db.scalar(select(Chat.id).where(
                Chat.active.is_not(None), Chat.claim.is_(None), Chat.paused.is_(False)
            ).order_by(Chat.updated, Chat.id).limit(1))
        if not sid:
            return None
        with self.store.locked(sid) as (db, c):
            if c.claim or c.paused or not c.active:
                return None
            r = db.get(Run, c.active)
            if not r or r.status != "pending" or r.host != r.id:
                return None
            prior = history(db, sid)
            c.claim = r.claim = str(uuid4())
            c.worker = r.worker = worker
            c.expires = time.time() + self.ttl
            r.status, r.started = "running", time.time()
            record(db, c, r, "claimed", mode=self.store.cfg.mode)
            return Job(sid, r.id, r.claim, worker, r.text, prior)

    def controls(self, job, renew=False):
        with self.store.locked(job.sid) as (db, c):
            check(c, job)
            if renew:
                c.expires = time.time() + self.ttl
            if c.stopping:
                return [{"stop": True}]
            guides = db.scalars(select(Run).where(
                Run.sid == job.sid, Run.host == job.rid, Run.claim == job.claim,
                Run.worker == job.worker, Run.status == "guiding"
            ).order_by(Run.created, Run.id).limit(1))
            packets = []
            for g in guides:
                if g.dispatched:
                    break  # Only one write may be awaiting acknowledgment.
                # A crash after this commit is ambiguous. Never send this UUID twice.
                g.dispatched = True
                record(db, c, g, "dispatch", priority=g.priority)
                packets.append(dict(run_id=g.id, text=g.text, priority=g.priority))
            return packets

    def emit(self, job, rid, kind, data):
        with self.store.locked(job.sid) as (db, c):
            check(c, job)
            r = db.get(Run, rid)
            if not r or (r.sid, r.host, r.claim, r.worker) != (c.id, job.rid, job.claim, job.worker):
                raise LostLease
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
            elif kind == "result":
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
        with self.store.locked(job.sid) as (db, c):
            check(c, job)
            self._close(db, c, "cancelled" if c.stopping else status, error)

    def expire(self):
        now = time.time()
        with self.store.tx(False) as db:
            sids = list(db.scalars(select(Chat.id).where(Chat.expires <= now).limit(20)))
        for sid in sids:
            with self.store.locked(sid) as (db, c):
                if c.active and c.claim and c.expires and c.expires <= now:
                    self._close(db, c, "unknown", "执行器失联，确认原任务已停止后再恢复队列。")

    @staticmethod
    def _close(db, c, status, error):
        r = db.get(Run, c.active)
        if status == "failed" and r.error:
            error = r.error
        r.status, r.ready, r.error = status, False, error
        c.paused = status == "unknown"
        record(db, c, r, status, error=error)
        retry = []
        for g in db.scalars(select(Run).where(
            Run.sid == c.id, Run.kind == "guide", Run.host == r.id, Run.claim == r.claim
        ).order_by(Run.created, Run.id)):
            if g.status in ("done", "failed"):
                continue
            if g.status == "rejected" or not g.dispatched:
                # Proven not written. Preserve its ID and give it the first available turn.
                if status != "cancelled":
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
