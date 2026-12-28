"""Forward exactly one metered request per attempt. Counts reported by a stream are cumulative."""
from __future__ import annotations

import re
import time

from sqlalchemy import select

from .models import ModelAttempt, ProjectBudget, RunStep, ToolCall, UsageDay
from .store import Conflict, LostLease, iso, record

KINDS = {"model_started", "model_finished", "tool_started", "tool_completed", "tool_rejected"}


def _scope(db, project, day):
    # Lock in a consistent order: chat, project budget, UTC bucket. Use current reads for MySQL.
    limits = db.get(ProjectBudget, project, with_for_update=True)
    if not limits:
        raise Conflict("项目没有可用额度。", 429)
    bucket = db.get(UsageDay, (project, day), with_for_update=True)
    if not bucket:
        bucket = UsageDay(project=project, day=day, held=0, known=0)
        db.add(bucket)
        db.flush()
    return limits, bucket


def reserve(db, attempt):
    limits, bucket = _scope(db, attempt.project, attempt.day)
    if (not 0 < attempt.reserve <= limits.request_limit or limits.running >= limits.parallel
            or bucket.held + bucket.known + attempt.reserve > limits.daily):
        raise Conflict("本次请求超过项目并发或词元预算，未向模型发出请求。", 429)
    limits.running += 1
    bucket.held += attempt.reserve
    db.add(attempt)


def _count(value):
    return value if type(value) is int and 0 <= value <= 2_147_483_647 else None


def settle(db, row, data, run=None, *, correction=None):
    """Store the last report once. Missing values hold credit until an explicit reconciliation."""
    if not row or row.metering != ("unknown" if correction else "reserved"):
        return False
    limits, bucket = _scope(db, row.project, row.day)
    if not correction:
        limits.running -= 1
        row.outcome = data["outcome"]
        row.duration_ms = _count(data.get("duration_ms"))
    inp, out = (_count(data.get(k)) for k in ("input_tokens", "output_tokens"))
    if row.outcome == "not_sent":
        inp = out = 0
    elif inp is None or out is None or (not correction and not (inp or out)):
        if correction:
            raise Conflict("补记时须填写已核实的输入、输出词元。", 422)
        row.metering = "unknown"
        return True
    if correction:
        row.corrected_at = time.time()
        row.corrected_by, row.correction_ref = correction
    bucket.held -= row.reserve
    bucket.known += inp + out
    row.input_tokens, row.output_tokens = inp, out
    row.cache_read = _count(data.get("cache_read"))
    row.metering = "confirmed"
    if run:
        if row.run_id != run.id:
            raise LostLease
        if row.kind == "generation":
            run.input_tokens = (run.input_tokens or 0) + inp
            run.output_tokens = (run.output_tokens or 0) + out
    return True


def apply(db, c, run, kind, data):
    now = time.time()
    step_id = data["step_id"]
    step = db.get(RunStep, step_id)
    if step:
        if (step.run_id, step.host, step.claim, step.worker) != (
                run.id, c.active, c.claim, c.worker):
            raise LostLease
    elif kind == "model_started":
        step = RunStep(id=step_id, run_id=run.id, claim=c.claim, host=c.active,
                       worker=c.worker, created=now, tools=data["tools"])
        db.add(step)
        db.flush()
    else:
        raise LostLease

    if kind.startswith("model"):
        attempt = db.get(ModelAttempt, data["attempt_id"])
        if attempt and (attempt.run_id, attempt.step_id) != (run.id, step.id):
            raise LostLease
        if kind == "model_started":
            if attempt:
                # A duplicate begin must not be treated as permission to forward twice.
                raise LostLease
            reserve(db, ModelAttempt(id=data["attempt_id"], step_id=step.id, run_id=run.id,
                                     host=c.active, created=now, kind="generation",
                                     project=getattr(c, "project", None) or "_local",
                                     model=data["model"], reserve=data["reserve"], day=iso(now)[:10]))
        else:
            if not attempt:
                raise LostLease
            if not settle(db, attempt, data, run):
                return
            data = dict(data, metering=attempt.metering)
    else:
        key = data["tool_call_id"]
        if not re.fullmatch(r"[\w.:-]{1,160}", key, re.ASCII):
            raise LostLease
        name = data["tool"] if data["tool"] in step.tools else "unlisted"
        tool = db.get(ToolCall, (step_id, key))
        if kind in ("tool_started", "tool_rejected"):
            if tool or (name == "unlisted" and kind != "tool_rejected"):
                raise LostLease
            db.add(ToolCall(step_id=step_id, call_id=key, run_id=run.id, name=name, created=now,
                            status="invalid" if kind == "tool_rejected" else "running"))
        elif not tool or tool.name != name or tool.status != "running":
            raise LostLease
        else:
            tool.status, tool.duration_ms = data["status"], data["duration_ms"]
            tool.error = (data.get("error") or "")[:256] or None
            tool.evidence = data.get("evidence")
            if db.info.get("platform") and tool.evidence and tool.name in ("knowledge_search", "knowledge_open"):
                from .catalog import EXAMPLES
                from .knowledge_access import open_ref
                from .knowledge_models import Citation
                for ref in set(tool.evidence.get("references", [])):
                    if ref in EXAMPLES:
                        continue
                    open_ref(db, ref, c.project, c.owner_id, current=True, host=c.active)
                    if not db.get(Citation, (run.id, step.id, ref)):
                        db.add(Citation(run_id=run.id, step_id=step.id, chunk=ref))
        data = dict(data, tool=name)
    record(db, c, run, kind, **data)


def interrupt(db, host):
    for row in db.scalars(select(ModelAttempt).where(ModelAttempt.host == host.id,
                                                     ModelAttempt.metering == "reserved")):
        settle(db, row, {"outcome": "unknown"})
    stmt = select(ToolCall).join(RunStep, RunStep.id == ToolCall.step_id).where(
        RunStep.host == host.id, ToolCall.status == "running")
    for tool in db.scalars(stmt):
        tool.status = "interrupted"


def detail(a):
    return dict(attempt_id=a.id, run_id=a.run_id, host_run_id=a.host, step_id=a.step_id,
                job_id=a.job_id, kind=a.kind, model=a.model, outcome=a.outcome,
                metering=a.metering, input_tokens=a.input_tokens, output_tokens=a.output_tokens,
                cache_read=a.cache_read, held=a.reserve if a.metering != "confirmed" else 0,
                started_at=iso(a.created), duration_ms=a.duration_ms,
                corrected=bool(a.corrected_at))


def total(rows):
    rows = list(rows)
    return dict(input_tokens=sum(a.input_tokens or 0 for a in rows),
                output_tokens=sum(a.output_tokens or 0 for a in rows),
                cached_tokens=sum(a.cache_read or 0 for a in rows), attempts=len(rows),
                unknown=sum(a.metering == "unknown" for a in rows),
                reserved=sum(a.reserve for a in rows if a.metering != "confirmed"))
