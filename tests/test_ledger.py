"""A model attempt belongs to exactly one step, run, lease and budget."""
import time
from uuid import uuid4

import pytest
from sqlalchemy import select

from backend import ledger
from backend.config import Settings
from backend.dispatch import Dispatcher
from backend.models import ModelAttempt, ProjectBudget, Run, RunStep, ToolCall, UsageDay
from backend.store import Conflict, LostLease, Store


@pytest.fixture()
def chain(tmp_path):
    store = Store(Settings(database=f"sqlite:///{tmp_path / 'bill.db'}"))
    store.initialize()
    sid = store.create("cases")["id"]
    d = Dispatcher(store)
    a = store.submit(sid, "first", {"text": "A"})["id"]
    j = d.claim("pod-a/instance-a")
    d.emit(j, a, "ready", {})
    b, c = [store.submit(sid, s, {"target_run_id": a, "priority": q, "text": s})["id"]
            for s, q in [("B", "now"), ("C", "next")]]
    later = store.submit(sid, "D", {"text": "D"})["id"]
    try:
        yield d, j, a, b, c, later
    finally:
        store.engine.dispose()


def begin(d, job, rid, step=None, reserve=1000):
    step, attempt = step or str(uuid4()), str(uuid4())
    d.emit(job, rid, "model_started", dict(step_id=step, attempt_id=attempt, model="local",
                                          tools=["ops_inspect"], reserve=reserve))
    return dict(step_id=step, attempt_id=attempt)


def finish(d, job, rid, ids, inp, out):
    d.emit(job, rid, "model_finished", dict(ids, outcome="complete", input_tokens=inp,
                                           output_tokens=out, cache_read=0, duration_ms=15))


def test_billing_examples_exact_once_and_reconciliation(chain):
    d, job, a, b, c, later = chain
    ids = begin(d, job, a)
    finish(d, job, a, ids, 100, 20)
    finish(d, job, a, ids, 100, 20)
    finish(d, job, a, begin(d, job, a), 80, 30)
    for rid in (b, c):
        assert d.controls(job)[0]["run_id"] == rid
        d.emit(job, rid, "written", {})
    d.emit(job, a, "continued", {"by_run_id": b})
    d.emit(job, b, "echo", {})
    finish(d, job, b, begin(d, job, b), 50, 10)
    d.emit(job, b, "result", {"is_error": False})
    d.emit(job, c, "echo", {})
    missing = begin(d, job, c)
    finish(d, job, c, missing, None, None)
    d.emit(job, c, "result", {"is_error": False})
    with d.store.tx(False) as db:
        result = ledger.total(db.scalars(select(ModelAttempt)))
        assert result == dict(input_tokens=230, output_tokens=60, attempts=4, cached_tokens=0,
                              unknown=1, reserved=1000)
        assert db.get(Run, later).input_tokens is None
    d.finish(job, "done")
    job2 = d.claim("pod-b/instance-b")
    assert job2.rid == later
    finish(d, job2, later, begin(d, job2, later), 70, 20)
    d.finish(job2, "done")
    with d.store.tx() as db:
        row = db.get(ModelAttempt, missing["attempt_id"])
        day = db.get(UsageDay, (row.project, row.day))
        assert (day.known, day.held) == (380, 1000)
        values = dict(input_tokens=40, output_tokens=10)
        for expected in (True, False):
            assert ledger.settle(db, row, values, db.get(Run, c), correction=("user", "ticket")) == expected
        summary = ledger.total(db.scalars(select(ModelAttempt)))
        assert summary["unknown"] == 0
        assert summary["input_tokens"] + summary["output_tokens"] == day.known == 430
        assert day.held == 0
        assert db.get(ProjectBudget, "_local").running == 0
        assert [(db.get(Run, r).input_tokens, db.get(Run, r).output_tokens)
                for r in (a, b, c, later)] == [(180, 50), (50, 10), (40, 10), (70, 20)]


def test_retries_attempts_bound_to_steps_budget_blocks_before_model(chain):
    d, job, a, b, *_ = chain
    with d.store.tx() as db:
        limit = db.get(ProjectBudget, "_local")
        limit.parallel, limit.daily, limit.request_limit = 1, 1050, 1000
    with pytest.raises(Conflict):
        begin(d, job, a, reserve=1001)
    ids = begin(d, job, a)
    with pytest.raises(Conflict):
        begin(d, job, a, reserve=1)
    with pytest.raises(LostLease):
        finish(d, job, b, ids, 100, 5)
    d.emit(job, a, "model_finished", dict(ids, outcome="not_sent", duration_ms=1))
    ids2 = begin(d, job, a, ids["step_id"])
    finish(d, job, a, ids2, 100, 10)
    with pytest.raises(Conflict):
        begin(d, job, a)
    with d.store.tx(False) as db:
        assert len(list(db.scalars(select(RunStep)))) == 1
        assert [row.input_tokens for row in db.scalars(select(ModelAttempt).order_by(ModelAttempt.created))] == [0, 100]


def test_tools_stay_with_original_step_stop_and_late_completion(chain):
    d, job, a, b, *_ = chain
    ids = begin(d, job, a)
    finish(d, job, a, ids, 30, 5)
    meta = dict(step_id=ids["step_id"], tool_call_id="read1", tool="ops_inspect")
    d.emit(job, a, "tool_started", meta)
    assert d.controls(job)[0]["run_id"] == b
    d.emit(job, b, "written", {})
    with pytest.raises(LostLease):
        d.emit(job, b, "tool_completed", dict(meta, duration_ms=1, status="ok"))
    d.store.stop(job.sid, a)
    with pytest.raises(LostLease):
        d.emit(job, a, "tool_completed", dict(meta, duration_ms=1, status="ok"))
    with pytest.raises(LostLease):
        begin(d, job, b)
    d.finish(job, "cancelled")
    with pytest.raises(LostLease):
        d.emit(job, a, "delta", dict(text="late"))
    with d.store.tx(False) as db:
        assert db.get(ToolCall, (meta["step_id"], "read1")).status == "interrupted"
        assert db.get(Run, a).answer == ""


def test_expired_worker_holds_uncertain_attempt_and_cannot_charge_twice(chain):
    d, job, a, *_ = chain
    ids = begin(d, job, a)
    with d.store.locked(job.sid) as (_, chat):
        chat.expires = time.time() - 1
    d.expire()
    with pytest.raises(LostLease):
        finish(d, job, a, ids, 20, 2)
    with d.store.tx(False) as db:
        assert db.get(ModelAttempt, ids["attempt_id"]).metering == "unknown"
        assert db.get(ProjectBudget, "_local").running == 0
        assert db.scalar(select(UsageDay.held)) == 1000
