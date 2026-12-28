"""Separate preview, versioned approval, execution intent and observation records."""
from sqlalchemy import Boolean, Column, Float, ForeignKey, Index, Integer, JSON, String, UniqueConstraint

from .models import Base


class ChangePolicy(Base):
    __tablename__ = "ia_policies"
    project = Column(String(48), ForeignKey("ia_projects.id"), primary_key=True)
    version = Column(Integer, nullable=False)
    rules = Column(JSON, nullable=False)
    minutes = Column(Integer, nullable=False)


class TargetSettings(Base):
    __tablename__ = "ia_targets"
    project = Column(String(48), ForeignKey("ia_projects.id"), primary_key=True)
    target = Column(String(48), primary_key=True)
    resource = Column(String(240), nullable=False)
    version = Column(Integer, nullable=False)
    minimum = Column(Integer, nullable=False)
    maximum = Column(Integer, nullable=False)
    actions = Column(JSON, nullable=False)


class Preview(Base):
    __tablename__ = "ia_change_previews"
    id = Column(String(36), primary_key=True)
    project = Column(String(48), index=True, nullable=False)
    uid = Column(String(36), nullable=False)
    run_id = Column(String(36), ForeignKey("ia_runs.id"), nullable=False, index=True)
    target = Column(String(48), nullable=False)
    action = Column(String(16), nullable=False)
    desired = Column(Integer)
    plan = Column(JSON, nullable=False)
    sample = Column(JSON, nullable=False)
    baseline = Column(JSON, nullable=False)
    created = Column(Float(53), nullable=False)
    expires = Column(Float(53), nullable=False)


class Change(Base):
    __tablename__ = "ia_changes"
    id = Column(String(36), primary_key=True)
    project = Column(String(48), ForeignKey("ia_projects.id"), nullable=False)
    uid = Column(String(36), ForeignKey("ia_users.id"), nullable=False)
    preview = Column(String(36), ForeignKey("ia_change_previews.id"), nullable=False)
    revision = Column(Integer, nullable=False)
    status = Column(String(24), nullable=False)
    level = Column(Integer, nullable=False, default=1)
    follow = Column(Boolean, nullable=False)
    created = Column(Float(53), nullable=False)
    updated = Column(Float(53), nullable=False)
    expires = Column(Float(53))
    reason = Column(String(256))
    __table_args__ = (Index("ia_change_inbox","project","status","updated"),
                      Index("ia_change_work","status","updated"))


class Revision(Base):
    __tablename__ = "ia_change_revisions"
    change = Column(String(36), ForeignKey("ia_changes.id"), primary_key=True)
    revision = Column(Integer, primary_key=True, autoincrement=False)
    preview = Column(String(36), ForeignKey("ia_change_previews.id"), unique=True, nullable=False)
    frozen = Column(JSON)
    created = Column(Float(53), nullable=False)


class Decision(Base):
    __tablename__ = "ia_approval_steps"
    change = Column(String(36), ForeignKey("ia_changes.id"), primary_key=True)
    revision = Column(Integer, primary_key=True, autoincrement=False)
    level = Column(Integer, primary_key=True, autoincrement=False)
    actor = Column(String(36), nullable=False)
    decision = Column(String(16), nullable=False)
    reason = Column(String(256))
    created = Column(Float(53), nullable=False)
    __table_args__ = (UniqueConstraint("change", "revision", "actor"),)


class ResourceGuard(Base):
    __tablename__ = "ia_resource_guards"
    resource = Column(String(240), primary_key=True)
    execution = Column(String(36))


class Execution(Base):
    __tablename__ = "ia_executions"
    id = Column(String(36), primary_key=True)
    change = Column(String(36), ForeignKey("ia_changes.id"), nullable=False)
    revision = Column(Integer, nullable=False)
    status = Column(String(24), nullable=False)
    owner = Column(String(96), nullable=False)
    claim = Column(String(36), nullable=False)
    observed = Column(JSON)
    created = Column(Float(53), nullable=False)
    updated = Column(Float(53), nullable=False)
    deadline = Column(Float(53), nullable=False)
    __table_args__ = (UniqueConstraint("change", "revision"),Index("ia_exec_pick","status","updated"))


class Attempt(Base):
    __tablename__ = "ia_execution_attempts"
    execution = Column(String(36), ForeignKey("ia_executions.id"), primary_key=True)
    resource_version = Column(String(96), nullable=False)
    sent = Column(Float(53), nullable=False)
    accepted = Column(Float(53))
    receipt = Column(JSON)
    previous_pods = Column(JSON, nullable=False)


class FollowUp(Base):
    __tablename__ = "ia_follow_up"
    change = Column(String(36), ForeignKey("ia_changes.id"), primary_key=True)
    revision = Column(Integer, primary_key=True, autoincrement=False)
    run_id = Column(String(36), ForeignKey("ia_runs.id"), unique=True, nullable=False)
