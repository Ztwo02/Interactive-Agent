"""Transactional dispatch tests. IA_TEST_DATABASE_URL opts into an empty test-only MySQL schema."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import json
import os
from threading import Barrier
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from redis.exceptions import RedisError
from platform_helpers import disposable

from backend.config import Settings
from backend.dispatch import Dispatcher
from backend.store import Conflict, LostLease, Store
from backend.transport import Mailbox, advance_cursor, export_events, next_batch


@pytest.fixture
def store(tmp_path):
    with disposable(tmp_path) as cfg:
        db = Store(Settings(database=cfg.database))
        try:
            db.initialize()
            yield db
        finally:
            db.engine.dispose()


@pytest.fixture
def sid(store):
    return store.create("test")["id"]


def submit(store, sid, text, **extra):
    return store.submit(sid, str(uuid4()), dict(text=text, **extra))["id"]


def active(store, sid):
    rid = submit(store, sid, "first")
    d = Dispatcher(store)
    job = d.claim("worker-a")
    assert job.rid == rid
    d.emit(job, rid, "ready", {})
    return d, job


def runs(store, sid):
    return {r["id"]: r for r in store.snapshot(sid)["runs"]}


def race(count, fn):
    """Release all contenders together. Each operation opens a separate transaction."""
    gate = Barrier(count, timeout=10)

    def contender(i):
        gate.wait()
        return fn(i)

    with ThreadPoolExecutor(max_workers=count) as pool:
        return list(pool.map(contender, range(count)))


def test_repeated_two_worker_handoff(store):
    """Each iteration has a new chat and two distinct queued rows, not a replay of one race."""
    for iteration in range(int(os.getenv("IA_RACE_ROUNDS", "2"))):
        sid = store.create(f"claim-{iteration}")["id"]
        ids = [submit(store, sid, k) for k in ("A", "B", "C")]
        for index, rid in enumerate(ids):
            contenders = race(2, lambda i: Dispatcher(store).claim(f"worker-{i}"))
            job, = [j for j in contenders if j]
            assert job.rid == rid
            assert store.snapshot(sid)["queue"] == ids[index+1:]

            def release(_):
                try:
                    Dispatcher(store).finish(job, "done")
                    return 1
                except LostLease:
                    return 0
            assert sum(race(2, release)) == 1
            after = store.snapshot(sid)
            assert after["active_run_id"] == (ids[index+1] if index < 2 else None)
            assert after["queue"] == ids[index+2:]
        assert [e["run_id"] for e in store.events(sid) if e["kind"] == "promoted"] == ids[1:]


def test_simultaneous_claim_and_finish_promote_exactly_one_head(store, sid):
    a, b, c = [submit(store, sid, text) for text in ("A", "B", "C")]
    jobs = race(6, lambda i: Dispatcher(store).claim(f"worker-{i}"))
    (job,) = [j for j in jobs if j]
    assert job.rid == a
    assert store.snapshot(sid)["queue"] == [b, c]

    def release(_):
        try:
            Dispatcher(store).finish(job, "done")
            return True
        except LostLease:
            return False

    assert sum(race(6, release)) == 1
    assert store.snapshot(sid)["active_run_id"] == b
    assert runs(store, sid)[c]["after_run_id"] == b
    d = Dispatcher(store)
    second = d.claim("worker-b")
    assert second.rid == b and second.claim != job.claim
    assert not release(0)
    assert d.claim("worker-c") is None
    d.finish(second, "done")
    third = d.claim("worker-c")
    assert third.rid == c
    d.finish(third, "done")
    assert not d.claim("worker-a")
    events = store.events(sid)
    assert [e["run_id"] for e in events if e["kind"] == "promoted"] == [b, c]
    assert [e["id"] for e in events] == list(range(1, len(events) + 1))


def test_duplicate_submissions_and_payload_mismatch(store, sid):
    results = race(5, lambda _: store.submit(sid, "key", {"text": "a"}))
    assert len({r["id"] for r in results}) == 1
    assert len(store.events(sid)) == 1
    with pytest.raises(Conflict):
        store.submit(sid, "key", {"text": "b"})
    other = store.create("other")["id"]
    assert store.submit(other, "key", {"text": "a"})["id"] != results[0]["id"]


def test_queue_submission_racing_handoff_never_strands_a_task(store, sid):
    d, job = active(store, sid)
    _, rid = race(2, lambda i: submit(store, sid, "second") if i else d.finish(job, "done"))
    assert store.snapshot(sid)["active_run_id"] == rid
    assert store.snapshot(sid)["queue"] == []
    assert d.claim("new-worker").rid == rid


@pytest.mark.parametrize("level", ["now", "next"])
def test_guide_is_claim_bound_and_events_have_independent_owners(store, sid, level):
    d, job = active(store, sid)
    g = submit(store, sid, "change it", target_run_id=job.rid, priority=level)
    queued = submit(store, sid, "later")
    assert len({g, job.rid, queued}) == 3
    for impostor in (replace(job, worker="worker-b"), replace(job, claim=str(uuid4()))):
        with pytest.raises(LostLease):
            d.controls(impostor)
        with pytest.raises(LostLease):
            d.emit(impostor, g, "delta", {"text": "forged"})
        with pytest.raises(LostLease):
            d.finish(impostor, "done")
    with pytest.raises(LostLease):
        d.emit(job, queued, "delta", {"text": "early"})
    packets = race(3, lambda _: d.controls(job, renew=True))
    assert [item for batch in packets for item in batch] == [
        {"run_id": g, "text": "change it", "priority": level}
    ]
    assert not d.controls(job)
    d.emit(job, g, "written", {"priority": level})
    d.emit(job, job.rid, "delta", {"text": "old answer"})
    d.emit(job, job.rid, "result", {"input_tokens": 2, "output_tokens": 1, "is_error": level == "now"})
    assert store.snapshot(sid)["active_run_id"] == job.rid
    d.emit(job, g, "echo", {})
    d.emit(job, g, "delta", {"text": "new answer"})
    d.emit(job, g, "result", {"input_tokens": 7, "output_tokens": 3})
    rows = runs(store, sid)
    assert (rows[g]["host_run_id"], rows[g]["worker_id"]) == (job.rid, job.worker)
    assert (rows[g]["answer"], rows[g]["input_tokens"], rows[g]["output_tokens"]) == ("new answer", 7, 3)
    assert (rows[job.rid]["answer"], rows[job.rid]["input_tokens"]) == ("old answer", 2)
    assert store.snapshot(sid)["queue"] == [queued]
    guide_events = store.events(sid, rid=g)
    assert all((e["run_id"], e["host_run_id"]) == (g, job.rid) for e in guide_events)
    assert store.events(sid, guide_events[-2]["id"], rid=g) == guide_events[-1:]
    with pytest.raises(Conflict):
        store.events(store.create("other")["id"], rid=g)
    d.finish(job, "done")
    following = d.claim("worker-b")
    assert following.rid == queued
    d.emit(following, queued, "ready", {})
    with pytest.raises(Conflict):
        submit(store, sid, "stale target", target_run_id=job.rid, priority=level)
    with pytest.raises(LostLease):
        d.emit(job, g, "delta", {"text": "late"})
    assert d.controls(following) == []


def test_optimistic_edit_race_reorder_withdraw_and_convert(store, sid):
    d, job = active(store, sid)
    b, c, e = [submit(store, sid, text) for text in ("B", "C", "E")]
    version = store.snapshot(sid)["version"]

    def edit(i):
        try:
            store.edit(sid, version, rid=b, content=f"edited {i}")
            return f"edited {i}"
        except Conflict:
            return None

    (winner,) = [x for x in race(4, edit) if x is not None]
    assert runs(store, sid)[b]["text"] == winner
    with pytest.raises(Conflict):
        store.edit(sid, version, rid=c)
    version += 1
    with pytest.raises(Conflict):
        store.edit(sid, version, order=[c, b, b])
    state = store.edit(sid, version, order=[e, c, b])
    assert store.snapshot(sid)["queue"] == [e, c, b]
    after = store.edit(sid, state["version"], rid=c)
    assert store.edit(sid, state["version"], rid=c) == after
    assert runs(store, sid)[c]["text"] == ""
    body = dict(target_run_id=job.rid, run_id=b, priority="next", version=state["version"])
    with pytest.raises(Conflict):
        store.submit(sid, "move", body)
    body["version"] = after["version"]
    converted = store.submit(sid, "move", body)
    assert store.submit(sid, "move", body) == converted
    assert converted["id"] == b
    assert store.snapshot(sid)["queue"] == [e]
    assert d.controls(job) == [{"run_id": b, "text": winner, "priority": "next"}]
    d.emit(job, b, "result", {"is_error": False})
    d.finish(job, "done")
    assert d.claim("next-worker").rid == e


def test_conversion_racing_release_can_only_take_one_path(store, sid):
    d, job = active(store, sid)
    rid = submit(store, sid, "waiting")
    version = store.snapshot(sid)["version"]

    def contender(index):
        if index:
            d.finish(job, "done")
        else:
            try:
                store.submit(sid, "move", dict(run_id=rid, version=version,
                                               priority="now", target_run_id=job.rid))
            except Conflict:
                return  # Handoff won. The row was promoted before it could be converted.

    race(2, contender)
    # Even when conversion wins, the worker never polled, so no Pi command can have been written.
    assert d.claim("worker-b").rid == rid
    assert not store.snapshot(sid)["queue"]
    assert len([e for e in store.events(sid, rid=rid) if e["kind"] == "promoted"]) == 1


@pytest.mark.parametrize("failure", ["lost", "unknown", "missing_ack"])
def test_uncertain_delivery_pauses_queue_and_never_replays_guide(store, sid, failure):
    d, job = active(store, sid)
    g = submit(store, sid, "guide", target_run_id=job.rid, priority="next")
    b = submit(store, sid, "waiting")
    assert d.controls(job)[0]["run_id"] == g
    if failure == "lost":
        with store.locked(sid) as (_, c):
            c.expires = 1
        with pytest.raises(LostLease):
            d.controls(job, renew=True)
        d.expire()
        d.expire()
    else:
        if failure == "unknown":
            d.emit(job, g, "unknown", {})
        d.finish(job, "failed")
    state = store.snapshot(sid)
    assert state["paused"] and state["queue"] == [b]
    assert runs(store, sid)[g]["status"] == "unknown"
    assert d.claim("replacement") is None
    with pytest.raises(Conflict):
        store.resume(sid, state["version"] - 1)
    store.resume(sid, state["version"])
    following = d.claim("replacement")
    assert following.rid == b and d.controls(following) == []
    with pytest.raises(LostLease):
        d.finish(job, "done")


@pytest.mark.parametrize("claimed", [False, True])
def test_cancel_keeps_followups_and_rejects_late_guidance(store, sid, claimed):
    a, b = [submit(store, sid, text) for text in ("A", "B")]
    d = Dispatcher(store)
    if claimed:
        job = d.claim("worker-a")
        d.emit(job, a, "ready", {})
    store.stop(sid, a)
    if claimed:
        assert d.controls(job) == [{"stop": True}]
        with pytest.raises(Conflict):
            submit(store, sid, "late", target_run_id=a, priority="now")
        assert d.claim("worker-b") is None
        d.finish(job, "done")
    assert runs(store, sid)[a]["status"] == "cancelled"
    assert d.claim("worker-b").rid == b


@pytest.mark.asyncio
async def test_lost_redis_hint_still_delivers_only_to_owner(store, sid):
    d, job = active(store, sid)
    g = submit(store, sid, "private text", target_run_id=job.rid, priority="now")
    mailbox = Mailbox(store.cfg)
    mailbox.client = MagicMock()
    pipe = MagicMock()
    mailbox.client.pipeline.return_value.__aenter__.return_value = pipe
    pipe.rpush.return_value = pipe.ltrim.return_value = pipe.expire.return_value = pipe
    pipe.execute = AsyncMock(side_effect=RedisError("offline"))
    await mailbox.signal(job.worker, g)
    pipe.rpush.assert_called_once_with(f"ia:inbox:{job.worker}", g)
    assert d.controls(job)[0]["run_id"] == g
    assert not d.controls(job)


@pytest.mark.asyncio
async def test_kafka_uncertain_ack_repeats_same_event_id_then_advances(store, sid):
    store.cfg = replace(store.cfg, kafka="mock")
    rid = submit(store, sid, "A")
    submit(store, sid, "B")
    first, second = store.events(sid)
    assert not advance_cursor(store, sid, 2)
    seen = []

    class FakeProducer:
        async def send_and_wait(self, topic, body, *, key):
            assert topic == store.cfg.topic
            raw = json.loads(body)
            assert key.decode() == raw["run_id"]
            seen.append(raw)
            if len(seen) in (1, 3):
                raise ConnectionError("broker accepted frame but ack lost")

    for _ in range(2):
        with pytest.raises(ConnectionError):
            await asyncio.wait_for(export_events(store, FakeProducer()), 3)
    assert seen == [first, first, second]
    assert seen[0]["run_id"] == rid
    assert seen[0]["event_id"] == seen[1]["event_id"]
    assert next_batch(store) == [second]
    assert sum(race(3, lambda _: advance_cursor(store, sid, 2))) == 1
    assert not next_batch(store)


def test_export_enabled_does_not_republish_old_chats(store, sid):
    submit(store, sid, "private")
    assert not next_batch(store)
    store.cfg = replace(store.cfg, kafka="mock")
    new = submit(store, sid, "visible")
    assert [e["run_id"] for e in next_batch(store)] == [new]
    assert advance_cursor(store, sid, 2)


def test_only_one_write_in_flight_and_history_uses_echo_order(store, sid):
    d, job = active(store, sid)
    a = submit(store, sid, "later", target_run_id=job.rid, priority="next")
    b = submit(store, sid, "first", target_run_id=job.rid, priority="now")
    assert [x["run_id"] for x in d.controls(job)] == [a]
    assert not d.controls(job)
    d.emit(job, a, "written", {})
    assert [x["run_id"] for x in d.controls(job)] == [b]
    d.emit(job, b, "written", {})
    for rid in [b, a]:
        d.emit(job, rid, "echo", {})
        d.emit(job, rid, "delta", {"text": rid})
        d.emit(job, rid, "result", {"is_error": False})
    d.finish(job, "done")
    submit(store, sid, "another")
    assert [x["content"] for x in d.claim("worker-b").history if x["role"] == "assistant"] == [b, a]


def test_known_failure_is_shown_only_for_the_affected_run(store, sid):
    d, job = active(store, sid)
    guide = submit(store, sid, "later", target_run_id=job.rid, priority="next")
    queued = submit(store, sid, "queued")
    assert d.controls(job, False)[0]["run_id"] == guide
    d.emit(job, guide, "written", {"priority": "next"})
    d.emit(job, job.rid, "result", {"is_error": True, "error_code": "Arrearage"})
    d.emit(job, guide, "echo", {})
    d.emit(job, guide, "result", {"is_error": True, "error_code": "RateLimit"})
    d.finish(job, "failed", "generic")
    records = runs(store, sid)
    assert "Arrearage" in records[job.rid]["error"]
    assert "限流" in records[guide]["error"]
    assert records[queued]["error"] is None
    assert [e["run_id"] for e in store.events(sid) if e["kind"] == "promoted"] == [queued]
