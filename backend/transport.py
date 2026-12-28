"""Optional transports. SQL owns routing, event order and replay."""
import asyncio
from collections import deque
from datetime import datetime, timezone
from contextlib import suppress
import json
import logging

from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import select

from .models import Chat, Event
from .data_tls import redis_options, broker_options
from .store import frame

log = logging.getLogger(__name__)


class Mailbox:
    """Low-latency wakeups contain only opaque IDs. Lost hints are harmless."""
    def __init__(self, cfg):
        self.cfg = cfg
        self.receipts = deque(maxlen=256)
        self.client = Redis.from_url(cfg.redis, decode_responses=True, socket_connect_timeout=.4,
                                     socket_timeout=1.2, **redis_options(cfg.redis)) if cfg.redis else None

    @staticmethod
    def key(worker):
        return f"ia:inbox:{worker or 'pending'}"

    def route(self, worker, project=None):
        if not self.cfg.platform:
            return self.key(worker)
        if not worker:
            return f"ia:{self.cfg.workspace}:pending"
        if project is None:
            from .identity import caller
            who = caller.get()
            project = who.project if who else "_"
        return f"ia:{self.cfg.workspace}:{project}:inbox:{worker}"

    async def signal(self, worker, rid, project=None):
        if self.client:
            try:
                key = self.route(worker, project)
                hint = "1" if self.cfg.platform and not worker else rid
                async with asyncio.timeout(.5):
                    async with self.client.pipeline() as pipe:
                        ack = await pipe.rpush(key, hint).ltrim(key, -128, -1).expire(key, 90).execute()
                        self.receipts.append(dict(key=key, run_id=rid, length=ack[0],
                                                  at=datetime.now(timezone.utc).isoformat()))
            except (TimeoutError, RedisError):
                log.warning("Redis hint unavailable; SQL polling remains active")

    async def wait(self, worker=None, project=None):
        if self.client:
            try:
                async with asyncio.timeout(1):
                    await self.client.blpop(self.route(worker, project), timeout=.4)
                return
            except (TimeoutError, RedisError):
                pass
        await asyncio.sleep(.12 if worker else .25)

    async def close(self):
        if self.client:
            await self.client.aclose()


def pending_rows(store):
    rows = select(Event).where(Event.export_pending.is_(True))
    if store.cfg.platform:
        rows = rows.join(Chat, Chat.id == Event.sid).where(
            Chat.project.is_not(None), Chat.owner_id.is_not(None), Event.schema_version == 2)
    return rows


EXPORT_FIELDS = frozenset({"step_id", "attempt_id", "input_tokens", "output_tokens", "duration_ms",
                           "request_id", "execution_id", "revision", "by_run_id"})


def metadata(e):
    # Do not serialize event payloads, even if a future event introduces sensitive keys.
    from uuid import UUID
    envelope = frame(e)
    safe = {}
    for name in EXPORT_FIELDS:
        value = e.data.get(name)
        if name.endswith("_id"):
            try:
                safe[name] = str(UUID(str(value)))
            except ValueError:
                pass
        elif type(value) is int and value >= 0:
            safe[name] = value
    envelope["data"] = safe
    return envelope


def next_batch(store):
    # Only events created while export was enabled are ever sent to Kafka.
    with store.tx(False) as db:
        first = db.scalar(pending_rows(store).order_by(Event.created, Event.seq).limit(1))
        sid = first.sid if first else None
        if not sid:
            return []
        pending = pending_rows(store).where(Event.sid == sid)
        format_event = metadata if store.cfg.platform else frame
        return [format_event(e) for e in db.scalars(pending.order_by(Event.seq).limit(128))]


def advance_cursor(store, sid, index):
    with store.locked(sid, internal=True) as (db, _):
        first = db.scalar(pending_rows(store).where(Event.sid == sid)
                          .order_by(Event.seq).limit(1))
        if not first or first.seq != index:
            return False
        first.export_pending = False
        return True


async def export_events(store, sender, stop=None):
    """Consumer contract: deduplicate by event_id, order by session cursor."""
    cfg = store.cfg
    while not (stop and stop.is_set()):
        frames = await asyncio.to_thread(next_batch, store)
        if not frames:
            await asyncio.sleep(.4)
            continue
        for e in frames:
            if stop and stop.is_set():
                return
            key = e["session_id"] if cfg.platform else (e["run_id"] or e["session_id"])
            await sender.send_and_wait(cfg.topic, json.dumps(e, ensure_ascii=False).encode(),
                                       key=key.encode())
            if not await asyncio.to_thread(advance_cursor, store, e["session_id"], e["id"]):
                break


async def relay(store, stop=None):
    from aiokafka import AIOKafkaProducer

    options = broker_options()
    while not (stop and stop.is_set()):
        sender = None
        try:
            sender = AIOKafkaProducer(bootstrap_servers=store.cfg.kafka, enable_idempotence=True, **options)
            await sender.start()
            await export_events(store, sender, stop)
        except Exception:
            log.warning("Kafka export paused; retrying from the last acknowledged event")
            await asyncio.sleep(3)
        finally:
            if sender:
                with suppress(Exception):
                    await asyncio.wait_for(sender.stop(), 3)


async def main():
    from .config import Settings
    from .lifecycle import supervise
    from .store import Store
    cfg = Settings.read()
    if not cfg.kafka or cfg.restore:
        raise RuntimeError("请在允许导出的环境中配置 Kafka。")
    store = Store(cfg)
    try:
        await asyncio.to_thread(store.initialize)
        await supervise(store, lambda stop: relay(store, stop))
    finally:
        store.engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
