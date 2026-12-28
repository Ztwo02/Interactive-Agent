"""Disrupt only the dedicated ia-trial Compose stack. Uses the empty ia_platform_test DB."""
from __future__ import annotations

import argparse
import asyncio
from contextlib import contextmanager, suppress
import json
import os
import secrets
import subprocess
from uuid import uuid4

from aiokafka import AIOKafkaConsumer, AIOKafkaProducer
from aiokafka.admin import AIOKafkaAdminClient, NewTopic
from dotenv import dotenv_values
from sqlalchemy import inspect
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError

from backend import identity
from backend.config import Settings
from backend.dispatch import Dispatcher
from backend.migrate import initialize
from backend.models import Base
from backend.store import LostLease, Store, db_time
from backend.transport import Mailbox, export_events, next_batch


@contextmanager
def freeze(component):
    if component not in ("redis", "mysql", "kafka"):
        raise ValueError("Unknown trial service")
    container = "ia-trial-" + component + "-1"
    project = subprocess.check_output(["docker", "inspect", "-f",
        '{{index .Config.Labels "com.docker.compose.project"}}', container], text=True).strip()
    if project != "ia-trial":
        raise RuntimeError("Not a trial container")
    subprocess.run(["docker", "pause", container], check=True, stdout=subprocess.DEVNULL)
    try:
        yield
    finally:
        subprocess.run(["docker", "unpause", container], check=True, stdout=subprocess.DEVNULL)


def exercise_config(profile):
    env = dotenv_values(profile)
    url = make_url(env["IA_TEST_DATABASE_URL"])
    if (url.host, url.port, url.database, url.username) != ("127.0.0.1",13416,"ia_platform_test","ia"):
        raise ValueError("Requires the local empty ia_platform_test database")
    if (make_url(env["IA_REDIS_URL"]).host, make_url(env["IA_REDIS_URL"]).port) != ("127.0.0.1",16491):
        raise ValueError("Requires local trial Redis")
    return Settings(database=env["IA_TEST_DATABASE_URL"]+"&connect_timeout=2&read_timeout=2&write_timeout=2",
                    platform=True, mode="pi", embedded=False, workspace="trial",
                    topic="ia.check." + uuid4().hex, kafka="127.0.0.1:29194", redis=env["IA_REDIS_URL"])


async def dispatch_test(store, marker):
    box = Mailbox(store.cfg)
    sid = store.create("isolated")["id"]
    d = Dispatcher(store)
    try:
        rid = store.submit(sid, "a", {"text":marker})["id"]
        await box.signal(None, rid)
        assert await box.client.lindex(box.route(None), -1) == "1"
        job = d.claim("worker-a/" + uuid4().hex)
        assert job.rid == rid
        d.emit(job,rid,"ready",{})
        g = store.submit(sid,"b",dict(target_run_id=rid,priority="now",text=marker))["id"]
        with freeze("redis"):
            await box.signal(job.worker, g)
            assert d.controls(job)[0]["run_id"] == g
            assert not d.controls(job)
        d.emit(job,g,"written",{})
        later = store.submit(sid,"c",dict(target_run_id=rid,priority="next",text=marker))["id"]
        await box.signal(job.worker, later)
        assert (await box.client.lindex(box.route(job.worker),-1)) == later
        d.emit(job, rid, "delta", {"text":marker})
        with freeze("mysql"):
            try:
                await asyncio.wait_for(asyncio.to_thread(d.controls, job, True), 8)
            except SQLAlchemyError:
                pass
            else:
                raise AssertionError("SQL unavailable but dispatch continued")
        with store.locked(sid) as (db, c):
            c.expires = db_time(db)-1
        d.expire()
        snap = store.snapshot(sid)
        assert snap["paused"] and snap["queue"] == [later]
        assert next(r for r in snap["runs"] if r["id"]==g)["status"] == "unknown"
        assert not d.claim("other")
        try:
            d.emit(job,g,"echo",{})
        except LostLease:
            pass
        else:
            raise AssertionError("Accepted a stale event")
        print("PASS Redis lost hint, SQL outage and worker loss before / after dispatch", flush=True)
        return sid
    finally:
        await box.close()


async def broker_test(store, sid, marker):
    cfg = store.cfg
    admin = AIOKafkaAdminClient(bootstrap_servers=cfg.kafka)
    await admin.start()
    try:
        await admin.create_topics([NewTopic(cfg.topic, num_partitions=1, replication_factor=1,
                                            topic_configs={"retention.ms":"3600000"})])
    finally:
        await admin.close()
    producer = AIOKafkaProducer(bootstrap_servers=cfg.kafka, enable_idempotence=True)
    consumer = AIOKafkaConsumer(cfg.topic, bootstrap_servers=cfg.kafka, group_id=None,
                                auto_offset_reset="earliest", enable_auto_commit=False)
    first = next_batch(store)[0]
    original = store.events(sid)
    expected = [e["event_id"] for e in original]
    assert "text" in json.dumps(original) and marker in json.dumps(original)
    await producer.start()
    await consumer.start()

    class AckLost:
        async def send_and_wait(self, *args, **kwargs):
            await producer.send_and_wait(*args, **kwargs)
            raise ConnectionError("injected receipt loss")

    try:
        with freeze("kafka"):
            try:
                await asyncio.wait_for(export_events(store, producer), .7)
            except TimeoutError:
                pass
            assert next_batch(store)[0] == first
        try:
            await asyncio.wait_for(export_events(store, AckLost()), 20)
        except ConnectionError:
            pass
        assert next_batch(store)[0] == first
        task = asyncio.create_task(export_events(store,producer))
        try:
            async with asyncio.timeout(20):
                while next_batch(store):
                    if task.done():
                        await task
                    await asyncio.sleep(.1)
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
        messages = []
        async with asyncio.timeout(15):
            while len(set(messages)) < len(expected):
                record = await consumer.getone()
                event = json.loads(record.value)
                assert record.key == sid.encode() and event["schema_version"] == 2
                assert marker.encode() not in record.value
                assert "claim" not in event["data"] and "text" not in event["data"]
                messages.append(event["event_id"])
        assert list(dict.fromkeys(messages)) == expected
        assert messages.count(expected[0]) >= 2
        print("PASS broker pause and receipt loss, raw", len(messages), "unique", len(expected),
              "pending", len(next_batch(store)), "sensitive payloads", 0, flush=True)
    finally:
        await consumer.stop()
        await producer.stop()


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--trial-profile", required=True)
    args = parser.parse_args()
    store = Store(exercise_config(args.trial_profile))
    if inspect(store.engine).get_table_names():
        raise RuntimeError("Refusing to test in a non-empty database")
    initialize(store, explicit=True)
    secret = secrets.token_urlsafe(20)
    uid = identity.bootstrap(store,"tester","Tester",secret)
    key = identity.sign_in(store,"tester",secret,"local")
    ctx = identity.caller.set(identity.Principal(uid,"orders",identity.digest(key)))
    try:
        marker = "unexportable-" + uuid4().hex
        sid = await dispatch_test(store,marker)
        await broker_test(store,sid,marker)
    finally:
        identity.caller.reset(ctx)
        Base.metadata.drop_all(store.engine)
        store.engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
