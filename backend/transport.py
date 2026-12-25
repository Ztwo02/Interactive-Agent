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

from .models import Event
from .store import frame

log = logging.getLogger(__name__)


class Mailbox:
    """Low-latency wakeups contain only opaque IDs. Lost hints are harmless."""
    def __init__(self, cfg):
        self.receipts = deque(maxlen=256)
        self.client = Redis.from_url(cfg.redis, decode_responses=True, socket_connect_timeout=.4,
                                     socket_timeout=1.2) if cfg.redis else None

    @staticmethod
    def key(worker):
        return f"ia:inbox:{worker or 'pending'}"

    async def signal(self, worker, rid):
        if self.client:
            try:
                key = self.key(worker)
                async with asyncio.timeout(.5):
                    async with self.client.pipeline() as pipe:
                        ack = await pipe.rpush(key, rid).ltrim(key, -128, -1).expire(key, 90).execute()
                        self.receipts.append(dict(key=key, run_id=rid, length=ack[0],
                                                  at=datetime.now(timezone.utc).isoformat()))
            except (TimeoutError, RedisError):
                log.warning("Redis hint unavailable; SQL polling remains active")

    async def wait(self, worker=None):
        if self.client:
            try:
                async with asyncio.timeout(1):
                    await self.client.blpop(self.key(worker), timeout=.4)
                return
            except (TimeoutError, RedisError):
                pass
        await asyncio.sleep(.12 if worker else .25)

    async def close(self):
        if self.client:
            await self.client.aclose()


def next_batch(store):
    # Only events created while export was enabled are ever sent to Kafka.
    with store.tx(False) as db:
        sid = db.scalar(select(Event.sid).where(Event.export_pending.is_(True))
                        .order_by(Event.created).limit(1))
        if not sid:
            return []
        pending = select(Event).where(Event.sid == sid, Event.export_pending.is_(True))
        return [frame(e) for e in db.scalars(pending.order_by(Event.seq).limit(128))]


def advance_cursor(store, sid, index):
    with store.locked(sid) as (db, _):
        first = db.scalar(select(Event).where(Event.sid == sid, Event.export_pending.is_(True))
                          .order_by(Event.seq).limit(1))
        if not first or first.seq != index:
            return False
        first.export_pending = False
        return True


async def export_events(store, sender):
    """Consumer contract: deduplicate by event_id, order by session cursor."""
    cfg = store.cfg
    while True:
        frames = await asyncio.to_thread(next_batch, store)
        if not frames:
            await asyncio.sleep(.4)
            continue
        for e in frames:
            key = e["run_id"] or e["session_id"]
            await sender.send_and_wait(cfg.topic, json.dumps(e, ensure_ascii=False).encode(),
                                       key=key.encode())
            if not await asyncio.to_thread(advance_cursor, store, e["session_id"], e["id"]):
                break


async def relay(store):
    from aiokafka import AIOKafkaProducer

    while True:
        sender = None
        try:
            sender = AIOKafkaProducer(bootstrap_servers=store.cfg.kafka, enable_idempotence=True)
            await sender.start()
            await export_events(store, sender)
        except Exception:
            log.warning("Kafka export paused; retrying from the last acknowledged event")
            await asyncio.sleep(3)
        finally:
            if sender:
                with suppress(Exception):
                    await asyncio.wait_for(sender.stop(), 3)
