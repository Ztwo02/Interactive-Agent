"""Read-only views for one conversation. Never expose connection strings or event bodies."""
import asyncio
from contextlib import suppress
import json
import math
from pathlib import Path
import time

from sqlalchemy import func, select

from .data_tls import broker_options
from .models import Event, ModelAttempt, Run, ToolCall
from .ledger import detail, total
from .store import iso, visible_summary
from .transport import Mailbox


def records(store, sid):
    """Read a consistent SQL snapshot. No task claims or model text leave this function."""
    with store.locked(sid, False) as (db, chat):
        runs = db.execute(select(
            Run.id, Run.host, Run.worker, Run.kind, Run.priority, Run.status,
            Run.created, Run.started, Run.input_tokens, Run.output_tokens,
        ).where(Run.sid == sid).order_by(Run.created, Run.id))
        rows = [dict(run_id=r.id, host_run_id=r.host, worker_id=r.worker,
                     kind=r.kind, priority=r.priority, status=r.status, created_at=iso(r.created),
                     started_at=iso(r.started) if r.started else None,
                     input_tokens=r.input_tokens, output_tokens=r.output_tokens) for r in runs]
        pending = db.scalar(select(func.count()).select_from(Event).where(
            Event.sid == sid, Event.export_pending.is_(True)))
        events = db.execute(select(
            Event.seq, Event.kind, Event.rid, Event.host, Event.worker, Event.created, Event.export_pending
        ).where(Event.sid == sid).order_by(Event.seq.desc()).limit(512))
        recent = [dict(seq=e.seq, kind=e.kind, run_id=e.rid, host_run_id=e.host, worker_id=e.worker,
                       created_at=iso(e.created), export_pending=e.export_pending) for e in events]
        data = dict(session=visible_summary(db, chat), runs=rows, events=recent, export_pending=pending)
        if store.cfg.platform:
            owned = select(Run.id).where(Run.sid == sid)
            attempts = list(db.scalars(select(ModelAttempt).where(
                ModelAttempt.run_id.in_(owned), ModelAttempt.project == chat.project)
                .order_by(ModelAttempt.created.desc())))
            tools = db.scalars(select(ToolCall).where(ToolCall.run_id.in_(owned))
                               .order_by(ToolCall.created.desc()).limit(200))
            data.update(attempts=[detail(a) for a in attempts[:200]], totals=total(attempts),
                        tools=[dict(step_id=t.step_id, run_id=t.run_id, tool=t.name, status=t.status,
                                    duration_ms=t.duration_ms) for t in tools])
        return data


def pods(path, *, optional=False):
    """Consume the optional, allow-listed local kubectl export. Never mount a kubeconfig."""
    if not path:
        return None
    try:
        with Path(path).open('rb') as f:
            snapshot = json.loads(f.read(256 * 1024))
    except FileNotFoundError:
        # The optional inventory volume may not have been populated yet.
        if optional:
            return None
        raise
    when = float(snapshot["sampled_at"])
    if not math.isfinite(when):
        raise ValueError("Invalid timestamp")
    rows = []
    for row in snapshot["pods"][:256]:
        keep = {name: str(row[name])[:253] for name in (
            "cluster", "namespace", "pod", "node", "phase", "started_at")}
        rows.append(dict(**keep, ready=row["ready"] is True, restarts=int(row["restarts"])))
    return dict(sampled_at=iso(when), items=rows)


async def redis_info(mailbox, rows):
    client = mailbox.client
    if client is None:
        return None
    run_ids = {r["run_id"] for r in rows}
    pending = mailbox.route(None)
    keys = [pending]
    for r in reversed(rows):
        key = mailbox.route(r["worker_id"])
        if key not in keys:
            keys.append(key)
        if len(keys) == 16:
            break
    async with asyncio.timeout(3):
        stats = await client.info("commandstats")
        async with client.pipeline(transaction=False) as pipe:
            for key in keys:
                pipe.llen(key).ttl(key)
            values = await pipe.execute()
    # BLPOP can remove a list between two read operations. TTL=-2 means the key is gone.
    return {
        "commands": [{"command": name.upper(), "calls": stats.get("cmdstat_" + name, {}).get("calls", 0)}
                     for name in ("rpush", "blpop", "ltrim", "expire")],
        "keys": [dict(key=k, pending=k == pending, length=values[i * 2], ttl=values[i * 2 + 1])
                 for i, k in enumerate(keys)],
        "receipts": [r for r in reversed(mailbox.receipts) if r["run_id"] in run_ids],
    }


def event_metadata(record, sid, run_ids):
    if not record.value or len(record.value) > 1024 * 1024:
        return None
    try:
        msg = json.loads(record.value)
        if not isinstance(msg, dict) or msg.get("session_id") != sid:
            return None
        rid, host, seq = msg.get("run_id"), msg.get("host_run_id"), msg["id"]
        if (rid is not None and rid not in run_ids) or (host is not None and host not in run_ids):
            return None
        if type(seq) is not int or seq < 1 or msg["event_id"] != f"{sid}:{seq}":
            return None
        if not isinstance(msg["kind"], str) or len(msg["kind"]) > 48:
            return None
        return dict(seq=seq, run_id=rid, host_run_id=host, kind=msg["kind"],
                    partition=record.partition, offset=record.offset, timestamp_ms=record.timestamp,
                    key_scope="session" if msg.get("schema_version") == 2 or not rid else "run",
                    key_matches=record.key == (sid if msg.get("schema_version") == 2 else (rid or sid)).encode())
    except (ValueError, TypeError, KeyError, RecursionError):
        return None


async def kafka_window(consumer, sid, run_ids):
    """Fixed upper watermarks, limited reads, no group commits or export cursor changes."""
    partitions = sorted(consumer.assignment(), key=lambda p: p.partition)
    if not partitions or len(partitions) > 64:
        raise ValueError("Unsupported partition count")
    beginning = await consumer.beginning_offsets(partitions)
    ends = await consumer.end_offsets(partitions)
    window = min(512, 4096 // len(partitions))
    starts = {p: max(beginning[p], ends[p] - window) for p in partitions}
    active = {p for p in partitions if starts[p] < ends[p]}
    for part in active:
        consumer.seek(part, starts[part])
    messages = []
    idle = 0
    for _ in range(32):
        if not active:
            break
        batches = await consumer.getmany(*active, timeout_ms=400, max_records=512)
        for part, batch in batches.items():
            if part not in active:
                continue
            for rec in batch:
                if starts[part] <= rec.offset < ends[part]:
                    msg = event_metadata(rec, sid, run_ids)
                    if msg:
                        messages.append(msg)
            if batch and batch[-1].offset >= ends[part] - 1:
                active.remove(part)
        # A seek can cross the first fetch timeout while the broker is still sending.
        # Only mark the remaining partitions incomplete after four empty polls.
        idle = 0 if any(batches.values()) else idle + 1
        if idle >= 4:
            break
    messages.sort(key=lambda m: m["seq"], reverse=True)
    return dict(partitions=[dict(partition=p.partition, beginning=beginning[p], start=starts[p],
                                 end=ends[p], complete=p not in active) for p in partitions],
                messages=messages)


async def kafka_info(cfg, sid, rows):
    if not cfg.kafka:
        return None
    from aiokafka import AIOKafkaConsumer
    consumer = AIOKafkaConsumer(
        cfg.topic, bootstrap_servers=cfg.kafka, group_id=None, enable_auto_commit=False,
        auto_offset_reset="latest", request_timeout_ms=3500, fetch_max_wait_ms=120, fetch_max_bytes=4 * 1024 * 1024,
        **broker_options(),
    )
    try:
        async with asyncio.timeout(6):
            await consumer.start()
            result = await kafka_window(consumer, sid, {r["run_id"] for r in rows})
            return dict(topic=cfg.topic, **result)
    finally:
        with suppress(Exception):
            await asyncio.wait_for(consumer.stop(), 2)


async def inspect_session(store, mailbox, sid, view):
    data = await asyncio.to_thread(records, store, sid)
    if store.cfg.platform and view != "sql":
        from .identity import project_scope
        def check_admin():
            with store.locked(sid, False) as (db, _):
                return project_scope(db, "admin")[1].id
        project = await asyncio.to_thread(check_admin)
    if view == "pods":
        data["pods"] = await asyncio.to_thread(
            pods, store.cfg.pods_file, optional=bool(store.cfg.platform and store.cfg.inspection_file)
        )
    elif store.cfg.platform and store.cfg.inspection_file and view in ("redis", "kafka"):
        from .inspection_sample import read_sample
        # The file is supplied by an operator. It never grants access to a conversation.
        sample = await asyncio.to_thread(read_sample, store.cfg, project, sid, data, view)
        data[view] = sample
        data["external_sample"] = True
    elif view == "redis":
        data["redis"] = await redis_info(mailbox, data["runs"])
    elif view == "kafka":
        data["kafka"] = await kafka_info(store.cfg, sid, data["runs"])
    if store.cfg.platform and view != "sql":
        await asyncio.to_thread(check_admin)
    return dict(**data, sampled_at=iso(time.time()))
