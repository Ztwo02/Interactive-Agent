"""Project-local aggregates. No account, prompt, resource, token, session or workload identifiers."""
import math

from sqlalchemy import func, select

from .change_models import Change
from .knowledge_models import Ingest, Source
from .models import Chat, Event, ModelAttempt, Run, ToolCall
from .store import db_time, iso


def distribution(values):
    values = sorted(values)
    def value(p):
        return round(values[math.ceil(len(values)*p)-1]) if values else None
    return {"samples":len(values), "median_ms":value(.5) if len(values)%2 else
            (round((values[len(values)//2-1]+values[len(values)//2])/2) if values else None),
            "p95_ms":value(.95)}


def overview(db, pid):
    now = db_time(db)
    def backlog(table, condition):
        count, first = db.execute(select(func.count(),func.min(table.created)).join(
            Chat,Chat.id==table.sid).where(Chat.project==pid,condition)).one()
        return {"count":count,"oldest_seconds":max(0,int(now-first)) if count else None}
    def count(model,*conditions):
        return db.scalar(select(func.count()).select_from(model).where(*conditions))

    # Bound returned samples and never materialize the event payloads.
    selected = (select(Run.id.label("rid"), Run.created.label("received"))
                .join(Chat,Chat.id==Run.sid)
                .where(Chat.project==pid, Run.created>=now-3600)
                .order_by(Run.created.desc(),Run.id).limit(500).subquery())
    first = db.execute(select(func.min(Event.created),selected.c.received)
                       .join(selected,selected.c.rid==Event.rid).where(Event.kind=="delta")
                       .group_by(selected.c.rid, selected.c.received))
    initial = distribution(max(0,(stamp-origin)*1000) for stamp,origin in first)
    tools = db.scalars(select(ToolCall.duration_ms).join(selected,selected.c.rid==ToolCall.run_id)
                        .where(ToolCall.duration_ms.is_not(None)))
    return {
        "sampled_at":iso(now),
        "pending":backlog(Run, Run.status=="pending"),
        "queued":backlog(Run, Run.status=="queued"),
        "outbox":backlog(Event, Event.export_pending.is_(True) & (Event.schema_version==2)),
        "running_chats":count(Chat,Chat.project==pid,Chat.claim.is_not(None)),
        "paused_chats":count(Chat,Chat.project==pid,Chat.paused.is_(True)),
        "expired_leases":count(Chat,Chat.project==pid,Chat.expires<=now),
        "unknown_usage":count(ModelAttempt,ModelAttempt.project==pid,ModelAttempt.metering=="unknown"),
        "uncertain_changes":count(Change,Change.project==pid,Change.status=="uncertain"),
        "recent_index_failures":db.scalar(select(func.count()).select_from(Ingest)
            .join(Source,Source.id==Ingest.source).where(Source.project==pid,
                Ingest.status.in_(("failed","unavailable")),Ingest.finished>=now-3600)),
        "recent":{"window_seconds":3600,"max_inputs":500,"first_delta":initial,"tool":distribution(tools)},
    }
