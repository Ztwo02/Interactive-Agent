"""Single-shot, conversation-scoped, metadata-only sample for isolated deployments."""
import argparse
import asyncio
import json
import os
import tempfile
import time
from pathlib import Path
from uuid import UUID

from redis.asyncio import Redis
from sqlalchemy import select

from backend.config import Settings
from backend.data_tls import redis_options
from backend.inspection_sample import MAX_BYTES
from backend.inspector import kafka_info
from backend.models import Chat, Run
from backend.store import Store


async def collect(cfg, project, sid, redis_url):
    """Use the operator's SQL SELECT account, read-only Redis client and Kafka client."""
    store = Store(cfg)
    try:
        with store.engine.connect() as db:
            if not db.scalar(select(Chat.id).where(Chat.id == sid, Chat.project == project)):
                raise ValueError("No such conversation in this project")
            rows = [dict(run_id=x.id, worker_id=x.worker) for x in db.execute(
                select(Run.id, Run.worker).where(Run.sid == sid).order_by(Run.created.desc()))]
    finally:
        store.engine.dispose()
    doc = dict(version=1, workspace=cfg.workspace, project=project, session_id=sid)
    if redis_url:
        r = Redis.from_url(redis_url, decode_responses=True, socket_timeout=2,
                           socket_connect_timeout=2, **redis_options(redis_url))
        try:
            keys = [f"ia:{cfg.workspace}:pending"]
            for run in rows:
                worker = run["worker_id"]
                key = f"ia:{cfg.workspace}:{project}:inbox:{worker}"
                if worker and key not in keys:
                    keys.append(key)
                if len(keys) == 16:
                    break
            async with r.pipeline(transaction=False) as pipe:
                for k in keys:
                    pipe.llen(k).ttl(k)
                values = await pipe.execute()
            doc["redis"] = dict(sampled_at=time.time(), keys=[
                dict(key=k, length=values[i*2], ttl=values[i*2+1]) for i,k in enumerate(keys)])
        finally:
            await r.aclose()
    if cfg.kafka:
        data = await kafka_info(cfg, sid, rows)
        data["messages"] = data["messages"][:512]
        doc["kafka"] = dict(**data, sampled_at=time.time())
    if len(json.dumps(doc).encode()) > MAX_BYTES:
        raise ValueError("Sample is too large")
    return doc


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for field in ("project","workspace","out"):
        p.add_argument("--"+field, required=True)
    p.add_argument("--session-id", type=UUID, required=True)
    args = p.parse_args()
    path = Path(args.out)
    cfg = Settings(database=os.environ["IA_OBSERVER_DATABASE"], platform=True, workspace=args.workspace,
                   kafka=os.getenv("IA_KAFKA_BOOTSTRAP",""), topic=os.environ["IA_KAFKA_TOPIC"])
    doc = asyncio.run(collect(cfg, args.project, str(args.session_id), os.getenv("IA_OBSERVER_REDIS")))
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False) as fp:
        json.dump(doc,fp)
    os.replace(fp.name, path)


if __name__ == "__main__":
    main()
