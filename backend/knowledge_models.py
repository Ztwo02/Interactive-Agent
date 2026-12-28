"""Each source is an independently grantable library. Versions never change their original locator."""
from sqlalchemy import (Boolean, Column, Float, ForeignKey, Index, Integer, JSON, LargeBinary,
                        String, Text, UniqueConstraint)

from .models import Base


class Source(Base):
    __tablename__ = "ia_knowledge_sources"
    id = Column(String(36), primary_key=True)
    project = Column(String(48), ForeignKey("ia_projects.id"), nullable=False, index=True)
    creator = Column(String(36), nullable=False)
    name = Column(String(256), nullable=False)
    kind = Column(String(12), nullable=False)
    repository = Column(String(160))
    branch = Column(String(120))
    directory = Column(String(240))
    revision = Column(String(64))
    version = Column(Integer, nullable=False, default=1)
    epoch = Column(Integer, nullable=False, default=1)
    enabled = Column(Boolean, nullable=False, default=True)
    discovered = Column(Float(53))
    expires = Column(Float(53), index=True)
    last_status = Column(String(24), nullable=False, default="pending")
    active_job = Column(String(36))
    created = Column(Float(53), nullable=False)


class Grant(Base):
    __tablename__ = "ia_knowledge_grants"
    source = Column(String(36), ForeignKey("ia_knowledge_sources.id"), primary_key=True)
    # A literal '*' is an explicit grant to current project members.
    subject = Column(String(36), primary_key=True)
    stamp = Column(String(36), nullable=False)


class Document(Base):
    __tablename__ = "ia_documents"
    id = Column(String(36), primary_key=True)
    source = Column(String(36), ForeignKey("ia_knowledge_sources.id"), nullable=False)
    path = Column(String(384), nullable=False)
    # The key stays case-sensitive on case-insensitive MySQL installations.
    path_hash = Column(String(64), nullable=False)
    active = Column(String(36))
    epoch = Column(Integer, nullable=False, default=1)
    __table_args__ = (UniqueConstraint("source", "path_hash"),)


class Version(Base):
    __tablename__ = "ia_document_versions"
    id = Column(String(36), primary_key=True)
    document = Column(String(36), ForeignKey("ia_documents.id"), nullable=False, index=True)
    epoch = Column(Integer, nullable=False)
    revision = Column(String(64), nullable=False)
    digest = Column(String(64), nullable=False)
    original = Column(String(64), nullable=False)
    parser = Column(String(64), nullable=False)
    split = Column(String(32), nullable=False)
    pages = Column(Integer, nullable=False)
    sections = Column(Integer, nullable=False)
    created = Column(Float(53), nullable=False)
    embedding = Column(String(160))
    dimensions = Column(Integer)
    __table_args__ = (UniqueConstraint("document", "epoch", "revision"),)


class Chunk(Base):
    __tablename__ = "ia_chunks"
    id = Column(String(36), primary_key=True)
    version = Column(String(36), ForeignKey("ia_document_versions.id"), nullable=False)
    seq = Column(Integer, nullable=False)
    location = Column(String(400), nullable=False)
    heading = Column(String(256), nullable=False)
    content = Column(Text, nullable=False)
    vector = Column(LargeBinary)
    __table_args__ = (UniqueConstraint("version", "seq"),)


class Ingest(Base):
    __tablename__ = "ia_ingest_jobs"
    id = Column(String(36), primary_key=True)
    source = Column(String(36), ForeignKey("ia_knowledge_sources.id"), nullable=False)
    actor = Column(String(36), nullable=False)
    mode = Column(String(12), nullable=False)
    original = Column(String(64))
    status = Column(String(24), nullable=False, default="waiting")
    created = Column(Float(53), nullable=False)
    started = Column(Float(53))
    finished = Column(Float(53))
    claim = Column(String(36))
    revision = Column(String(64))
    error = Column(String(256))
    result = Column(JSON)
    __table_args__ = (Index("ia_jobs_poll", "status", "mode", "created"),)


class Dependency(Base):
    """For a single Pi context the complete set of observed sources applies to all inputs."""
    __tablename__ = "ia_evidence_dependencies"
    host = Column(String(36), ForeignKey("ia_runs.id"), primary_key=True)
    document = Column(String(36), ForeignKey("ia_documents.id"), primary_key=True)
    source = Column(String(36), index=True, nullable=False)
    epoch = Column(Integer, nullable=False)
    document_epoch = Column(Integer, nullable=False)
    grant_stamp = Column(String(36), nullable=False)


class Citation(Base):
    __tablename__ = "ia_citations"
    run_id = Column(String(36), ForeignKey("ia_runs.id"), primary_key=True)
    step_id = Column(String(36), ForeignKey("ia_steps.id"), primary_key=True)
    chunk = Column(String(36), ForeignKey("ia_chunks.id"), primary_key=True)


class Preference(Base):
    __tablename__ = "ia_memories"
    id = Column(String(36), primary_key=True)
    project = Column(String(48), ForeignKey("ia_projects.id"), nullable=False)
    uid = Column(String(36), ForeignKey("ia_users.id"), nullable=False)
    name = Column(String(32), nullable=False)
    value = Column(String(64), nullable=False)
    version = Column(Integer, nullable=False, default=1)
    expires = Column(Float(53), nullable=False)
    __table_args__ = (UniqueConstraint("project", "uid", "name"),)
