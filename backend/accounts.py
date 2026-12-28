"""One installation, personal identities and project-scoped roles."""
from __future__ import annotations

from sqlalchemy import Boolean, Column, Float, ForeignKey, Index, Integer, JSON, String

from .models import Base


class Schema(Base):
    __tablename__ = "ia_schema"
    id = Column(Integer, primary_key=True, autoincrement=False)
    version = Column(Integer, nullable=False)
    platform = Column(Boolean, nullable=False)
    initialized = Column(Boolean, nullable=False, default=False)
    frozen = Column(Boolean, nullable=False, default=False)


class Department(Base):
    __tablename__ = "ia_departments"
    id = Column(String(36), primary_key=True)
    name = Column(String(100), unique=True, nullable=False)


class User(Base):
    __tablename__ = "ia_users"
    id = Column(String(36), primary_key=True)
    login = Column(String(64), unique=True, nullable=False)
    name = Column(String(80), nullable=False)
    department = Column(String(36), ForeignKey("ia_departments.id"), nullable=False)
    password_hash = Column(String(255), nullable=False)
    active = Column(Boolean, nullable=False, default=True)
    owner = Column(Boolean, nullable=False, default=False)
    version = Column(Integer, nullable=False, default=1)


class Login(Base):
    __tablename__ = "ia_logins"
    digest = Column(String(64), primary_key=True)
    uid = Column(String(36), ForeignKey("ia_users.id"), nullable=False, index=True)
    expires = Column(Float(precision=53), nullable=False, index=True)
    revoked = Column(Boolean, nullable=False, default=False)


class Throttle(Base):
    __tablename__ = "ia_signin_limits"
    id = Column(String(64), primary_key=True)
    reset = Column(Float(precision=53), nullable=False, index=True)
    count = Column(Integer, nullable=False)


class Project(Base):
    __tablename__ = "ia_projects"
    id = Column(String(48), primary_key=True)
    name = Column(String(100), nullable=False)
    version = Column(Integer, nullable=False, default=1)
    examples = Column(Boolean, nullable=False, default=False)


class Member(Base):
    __tablename__ = "ia_project_members"
    project = Column(String(48), ForeignKey("ia_projects.id"), primary_key=True)
    uid = Column(String(36), ForeignKey("ia_users.id"), primary_key=True, index=True)
    roles = Column(JSON, nullable=False)
    version = Column(Integer, nullable=False)


class Audit(Base):
    __tablename__ = "ia_audit_log"
    id = Column(String(36), primary_key=True)
    created = Column(Float(precision=53), nullable=False)
    actor = Column(String(36), nullable=False)
    project = Column(String(48))
    resource = Column(String(160), nullable=False)
    kind = Column(String(64), nullable=False)
    info = Column(JSON, nullable=False)
    trace = Column(String(36))
    __table_args__ = (Index("ia_audit_time", "project", "created"),)


class Mutation(Base):
    __tablename__ = "ia_mutations"
    digest = Column(String(64), primary_key=True)
    project = Column(String(48), nullable=False)
    actor = Column(String(36), nullable=False)
    kind = Column(String(64), nullable=False)
    fingerprint = Column(String(64), nullable=False)
    target = Column(String(100), nullable=False)
    created = Column(Float(precision=53), nullable=False)
