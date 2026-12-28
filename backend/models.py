"""Durable session, message reservation, and per-session append-only event stream."""
from sqlalchemy import BigInteger, Boolean, Column, Float, Index, Integer, JSON, String, Text, ForeignKey
from sqlalchemy.dialects.mysql import MEDIUMTEXT
from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    pass


class Chat(Base):
    __tablename__ = "ia_chats"
    id = Column(String(36), primary_key=True)
    project = Column("project_id", String(48))
    owner_id = Column(String(36))
    __table_args__ = (Index("ia_private_chats", "project_id", "owner_id", "updated"),)
    title = Column(String(160), nullable=False)
    version = Column(Integer, nullable=False, default=0)
    cursor = Column(Integer, nullable=False, default=0)
    active = Column(String(36), index=True)
    claim = Column(String(36))
    worker = Column(String(96))
    expires = Column(Float(precision=53), index=True)
    paused = Column(Boolean, nullable=False, default=False)
    stopping = Column(Boolean, nullable=False, default=False)
    updated = Column(Float(precision=53), nullable=False, index=True)


class Run(Base):
    """A queued row reserves the ID. Only active non-guide rows can own a claim."""
    __tablename__ = "ia_runs"
    id = Column(String(36), primary_key=True)
    sid = Column(String(36), ForeignKey("ia_chats.id"), nullable=False)
    requested_by = Column(String(36))
    auth_version = Column(Integer)
    account_version = Column(Integer)
    continued_by = Column(String(36))
    input_status = Column(String(16))
    host = Column(String(36), index=True)
    claim = Column(String(36))
    worker = Column(String(96))
    created = Column(Float(precision=53), nullable=False)
    started = Column(Float(precision=53))
    kind = Column(String(12), nullable=False)
    status = Column(String(16), nullable=False)
    priority = Column(String(4))
    position = Column(Integer)
    after_id = Column(String(36))
    dispatched = Column(Boolean, default=False, nullable=False)
    ready = Column(Boolean, default=False, nullable=False)
    text = Column(Text, nullable=False)
    answer = Column(Text().with_variant(MEDIUMTEXT(), "mysql"), default="", nullable=False)
    error = Column(String(256))
    input_tokens = Column(Integer)
    output_tokens = Column(Integer)
    __table_args__ = (
        Index("ia_order", "sid", "status", "position"),
        Index("ia_history", "sid", "created"),
    )


class Submission(Base):
    __tablename__ = "ia_submissions"
    sid = Column(String(36), ForeignKey("ia_chats.id"), primary_key=True)
    key_digest = Column(String(64), primary_key=True)
    fingerprint = Column(String(64), nullable=False)
    run_id = Column(String(36), nullable=False)


class Event(Base):
    __tablename__ = "ia_events"
    sid = Column(String(36), ForeignKey("ia_chats.id"), primary_key=True)
    seq = Column(Integer, primary_key=True, autoincrement=False)
    schema_version = Column(Integer, server_default="1", nullable=False)
    export_pending = Column(Boolean, index=True, nullable=False, default=False)
    rid = Column(String(36), index=True)
    host = Column(String(36))
    worker = Column(String(96))
    kind = Column(String(32), nullable=False)
    data = Column(JSON, nullable=False)
    created = Column(Float(precision=53), nullable=False)


class RunStep(Base):
    __tablename__ = "ia_steps"
    id = Column(String(36), primary_key=True)
    run_id = Column(String(36), ForeignKey("ia_runs.id"), index=True, nullable=False)
    host = Column(String(36), nullable=False)
    claim = Column(String(36), nullable=False)
    worker = Column(String(96), nullable=False)
    created = Column(Float(precision=53), nullable=False)
    tools = Column(JSON, nullable=False)


class ProjectBudget(Base):
    __tablename__ = "ia_budgets"
    project = Column(String(48), primary_key=True)
    parallel = Column(Integer, nullable=False, default=8)
    request_limit = Column(Integer, nullable=False, default=98304)
    daily = Column(BigInteger, nullable=False, default=10_000_000)
    running = Column(Integer, nullable=False, default=0)
    version = Column(Integer, nullable=False, server_default="1")
    queue_limit = Column(Integer, nullable=False, server_default="64")
    tool_limit = Column(Integer, nullable=False, server_default="12")


class UsageDay(Base):
    __tablename__ = "ia_daily_usage"
    project = Column(String(48), ForeignKey("ia_budgets.project"), primary_key=True)
    day = Column(String(10), primary_key=True)
    held = Column(BigInteger, nullable=False, default=0)
    known = Column(BigInteger, nullable=False, default=0)


class ModelAttempt(Base):
    __tablename__ = "ia_model_attempts"
    id = Column(String(36), primary_key=True)
    project = Column(String(48), index=True, nullable=False)
    step_id = Column(String(36), ForeignKey("ia_steps.id"), index=True)
    run_id = Column(String(36), ForeignKey("ia_runs.id"), index=True)
    job_id = Column(String(36), index=True)
    host = Column(String(36), index=True)
    kind = Column(String(16), nullable=False)
    model = Column(String(160), nullable=False)
    created = Column(Float(precision=53), nullable=False)
    day = Column(String(10), nullable=False)
    outcome = Column(String(16), nullable=False, default="inflight")
    metering = Column(String(16), nullable=False, default="reserved")
    reserve = Column(Integer, nullable=False)
    input_tokens = Column(Integer)
    output_tokens = Column(Integer)
    cache_read = Column(Integer)
    duration_ms = Column(Integer)
    corrected_at = Column(Float(precision=53))
    corrected_by = Column(String(36))
    correction_ref = Column(String(100))
    __table_args__ = (Index("ia_attempt_status", "project", "metering", "created"),)


class ToolCall(Base):
    __tablename__ = "ia_tool_calls"
    step_id = Column(String(36), ForeignKey("ia_steps.id"), primary_key=True)
    call_id = Column(String(160), primary_key=True)
    run_id = Column(String(36), ForeignKey("ia_runs.id"), index=True, nullable=False)
    name = Column(String(64), nullable=False)
    created = Column(Float(precision=53), nullable=False)
    status = Column(String(16), nullable=False)
    evidence = Column(JSON)
    duration_ms = Column(Integer)
    error = Column(String(256))
