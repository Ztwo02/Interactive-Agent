"""Durable session, message reservation, and per-session append-only event stream."""
from sqlalchemy import Boolean, Column, Float, Index, Integer, JSON, String, Text, ForeignKey
from sqlalchemy.dialects.mysql import MEDIUMTEXT
from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    pass


class Chat(Base):
    __tablename__ = "ia_chats"
    id = Column(String(36), primary_key=True)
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
    export_pending = Column(Boolean, index=True, nullable=False, default=False)
    rid = Column(String(36), index=True)
    host = Column(String(36))
    worker = Column(String(96))
    kind = Column(String(32), nullable=False)
    data = Column(JSON, nullable=False)
    created = Column(Float(precision=53), nullable=False)
