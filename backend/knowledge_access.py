"""One policy for search, Pi context, snapshots, old URLs and event replay."""
from __future__ import annotations

import time
from uuid import uuid4

from sqlalchemy import delete, select, update

from .accounts import Member, User
from .identity import invisible
from .knowledge_models import Chunk, Dependency, Document, Grant, Preference, Source, Version
from .models import Run
from .store import Conflict, iso

RESTRICTED = "来源权限已变更，相关内容已隐藏。"


def stamp(db, source, pid, uid, *, now=None):
    if (not source or source.project != pid or not source.enabled
            or (source.expires and source.expires <= (now or time.time()))):
        return None
    permission = db.get(Grant, (source.id, uid)) or db.get(Grant, (source.id, "*"))
    return permission.stamp if permission else None


def readable(db, pid, uid):
    return select(Source.id).join(Grant, Grant.source == Source.id).where(
        Source.project == pid, Source.enabled.is_(True),
        (Source.expires.is_(None) | (Source.expires > time.time())),
        Grant.subject.in_(["*", uid])).distinct()


def grants(db, source, subjects):
    desired = set(subjects)
    if (len(desired) != len(subjects) or ("*" in desired and len(desired) > 1)):
        raise Conflict("请明确选择全部成员或指定成员。", 422)
    for uid in sorted(desired - {"*"}):
        m, user = db.get(Member, (source.project, uid)), db.get(User, uid)
        if not m or "member" not in m.roles or not user or not user.active or user.id != uid:
            raise invisible()
    previous = {p.subject: p for p in db.scalars(select(Grant).where(Grant.source == source.id))}
    for uid in previous.keys() - desired:
        db.delete(previous[uid])
    for uid in desired - previous.keys():
        db.add(Grant(source=source.id, subject=uid, stamp=str(uuid4())))
    db.flush()


def invalidate(db, doc):
    # Retain stable identifiers for audit. A later re-import starts a new generation.
    ids = select(Version.id).where(Version.document == doc.id)
    db.execute(update(Chunk).where(Chunk.version.in_(ids)).values(content="", heading="", vector=None))
    doc.active = None
    doc.epoch += 1


def disable(db, source):
    source.enabled = False
    source.epoch += 1
    source.version += 1
    source.last_status = "revoked"
    source.active_job = None
    db.execute(delete(Grant).where(Grant.source == source.id))
    for doc in db.scalars(select(Document).where(Document.source == source.id)):
        invalidate(db, doc)


def blocked(db, chat, hosts=None):
    if not db.info.get("platform"):
        return set()
    q = select(Dependency).where(Dependency.host.in_(
        select(Run.id).where(Run.sid == chat.id) if hosts is None else hosts))
    denied, sources, now = set(), {}, time.time()
    for dep in db.scalars(q):
        if dep.source not in sources:
            source = db.get(Source, dep.source)
            sources[dep.source] = (source.epoch if source else None,
                                   stamp(db, source, chat.project, chat.owner_id, now=now))
        doc = db.get(Document, dep.document)
        if (not doc or doc.source != dep.source or doc.epoch != dep.document_epoch or not doc.active
                or sources[dep.source] != (dep.epoch, dep.grant_stamp)):
            denied.add(dep.host)
    return denied


def depend(db, host, document, source, permission):
    previous = db.get(Dependency, (host, document.id))
    if previous:
        if (previous.epoch, previous.document_epoch, previous.grant_stamp) != (
                source.epoch, document.epoch, permission):
            raise invisible()
        return
    db.add(Dependency(host=host, source=source.id, document=document.id, epoch=source.epoch,
                      document_epoch=document.epoch, grant_stamp=permission))
    db.flush()


def inherit(db, new_host, previous_hosts):
    if not previous_hosts:
        return
    # A summary is a view over the last authorized turns. No untracked plaintext cache.
    for row in db.scalars(select(Dependency).where(Dependency.host.in_(previous_hosts))):
        if not db.get(Dependency, (new_host, row.document)):
            db.add(Dependency(host=new_host, source=row.source, document=row.document, epoch=row.epoch,
                              document_epoch=row.document_epoch, grant_stamp=row.grant_stamp))
            db.flush()


def safe_run(item, denied):
    if item["host_run_id"] in denied:
        item.update(answer=RESTRICTED, text="已隐藏关联输入", restricted=True, tools=[], changes=[],
                    can_guide=False, error=None)
    return item


def safe_event(entry, denied):
    if entry["host_run_id"] in denied:
        entry.update(kind="restricted", data={"message": RESTRICTED})
    return entry


def label_sources(db, chat, items):
    """Decorate already-filtered snapshot copies, never persist titles into events."""
    from .accounts import Project
    from .catalog import EXAMPLES

    tools = [tool for run in items for tool in run.get("tools", [])
             if (tool.get("evidence") or {}).get("references")]
    if not tools:
        return
    refs = {ref for tool in tools for ref in tool["evidence"]["references"]}
    labels = {}
    if refs.intersection(EXAMPLES) and db.get(Project, chat.project).examples:
        for ref in refs.intersection(EXAMPLES):
            title, location, _ = EXAMPLES[ref]
            labels[ref] = dict(title=title, location=location, sample=True)
    # Check the same document generation and live grant as open_ref. One lookup
    # for the full conversation avoids an extra HTTP request per citation.
    ids = list(refs.difference(EXAMPLES))
    for start in range(0, len(ids), 500):
        query = (select(Chunk.id, Document.path, Chunk.heading, Chunk.location)
                 .join(Version, Version.id == Chunk.version)
                 .join(Document, Document.id == Version.document)
                 .where(Chunk.id.in_(ids[start:start+500]), Chunk.content != "",
                        Document.epoch == Version.epoch, Document.active.is_not(None),
                        Document.source.in_(readable(db, chat.project, chat.owner_id))))
        for ref, title, heading, location in db.execute(query):
            labels[ref] = dict(title=title, heading=heading, location=location)
    for tool in tools:
        evidence = tool["evidence"]
        visible = {ref: labels[ref] for ref in evidence["references"] if ref in labels}
        tool["evidence"] = {**evidence, "references": list(visible), "locators": visible}


def scope_tuple(db, ref, pid, uid, *, current=False):
    chunk = db.get(Chunk, ref)
    if not chunk or chunk.id != ref:
        raise invisible()
    version = db.get(Version, chunk.version)
    doc = db.get(Document, version.document)
    source = db.get(Source, doc.source)
    permission = stamp(db, source, pid, uid)
    if (not permission or not chunk.content or doc.epoch != version.epoch or not doc.active
            or (current and doc.active != version.id)):
        raise invisible()
    return source, doc, version, chunk, permission


def open_ref(db, ref, pid, uid, *, current=False, host=None):
    source, doc, version, chunk, permission = scope_tuple(db, ref, pid, uid, current=current)
    if host:
        depend(db, host, doc, source, permission)
    return dict(reference=ref, title=doc.path, heading=chunk.heading, text=chunk.content,
                location=chunk.location, version=version.revision, version_id=version.id,
                source_id=source.id, repository=source.repository, digest=version.digest,
                created_at=iso(version.created), updated=version.id != doc.active,
                checked_at=iso(source.discovered) if source.discovered else None)


PREFERENCES = {
    "length": {"brief": "用简短结论回答", "detail": "给出细节和依据"},
    "format": {"steps": "优先使用分步说明", "table": "对比多个选项时优先用表格"},
    "language": {"zh": "使用简体中文", "en": "Respond in English"},
}


def preferences(db, pid, uid):
    return list(db.scalars(select(Preference).where(Preference.project == pid, Preference.uid == uid,
                           Preference.expires > time.time()).order_by(Preference.name)))


def instruction(db, pid, uid):
    return "。".join(PREFERENCES[m.name][m.value] for m in preferences(db, pid, uid))


def announce(store, source_id):
    """Signal open sessions after commit, without acquiring chat locks under a source lock."""
    from .store import record
    with store.tx(False) as db:
        sids = db.scalars(select(Run.sid).join(Dependency, Dependency.host == Run.id)
                          .where(Dependency.source == source_id).distinct()).all()
    for sid in sids:
        with store.locked(sid, internal=True) as (db, c):
            denied = blocked(db, c)
            if c.active and c.active in denied:
                c.stopping = True
            record(db, c, None, "sources_changed")
