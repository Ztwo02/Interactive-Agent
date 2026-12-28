"""Versioned, restartable, additive migration. Existing rows are never assigned by inference."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import json
from pathlib import Path
import sqlite3
from uuid import uuid4

from sqlalchemy import func, inspect, select, text

from .accounts import Member, Schema, User
from . import change_models, knowledge_models  # register all tables on Base
from .models import Base, Chat, Event, ProjectBudget, Run, Submission

VERSION = 4

# Constant, reviewed DDL. No identifiers or data are taken from the command line.
ADDITIONS = {
    "ia_chats": {"owner_id": "VARCHAR(36)", "project_id": "VARCHAR(48)"},
    "ia_runs": {"requested_by": "VARCHAR(36)", "auth_version": "INTEGER",
                "account_version": "INTEGER", "continued_by": "VARCHAR(36)",
                "input_status": "VARCHAR(16)"},
    "ia_events": {"schema_version": "INTEGER NOT NULL DEFAULT 1"},
    "ia_budgets": {"version": "INTEGER NOT NULL DEFAULT 1", "queue_limit": "INTEGER NOT NULL DEFAULT 64",
                   "tool_limit": "INTEGER NOT NULL DEFAULT 12"},
}


@contextmanager
def schema_lock(store):
    with store.engine.connect() as con:
        if store.sqlite:
            con.exec_driver_sql("PRAGMA journal_mode=WAL")
            con.exec_driver_sql("BEGIN IMMEDIATE")
        elif con.scalar(text("SELECT GET_LOCK('ia_create_tables', 30)")) != 1:
            raise RuntimeError("Database initialization lock unavailable")
        try:
            yield con
            con.commit()
        except BaseException:
            con.rollback()
            raise
        finally:
            if not store.sqlite:
                con.execute(text("SELECT RELEASE_LOCK('ia_create_tables')"))
                con.commit()


def initialize(store, *, explicit=False, checkpoint=None):
    """Only a fresh single-process installation may self-bootstrap the private schema."""
    with schema_lock(store) as con:
        tables = set(inspect(con).get_table_names())
        row = (con.execute(select(Schema.__table__).where(Schema.id == 1)).mappings().first()
               if Schema.__tablename__ in tables else None)
        if row and row["platform"] and not store.cfg.platform:
            raise RuntimeError("不能用旧工作区打开个人账号库。")
        if row and row["frozen"] and not store.cfg.restore:
            raise RuntimeError("恢复库已冻结，请用 IA_RESTORE=1 核对停留中的申请与执行。")
        if store.cfg.restore and (not row or not row["frozen"] or not row["initialized"]
                                  or row["version"] != VERSION or not row["platform"]):
            raise RuntimeError("恢复核查只接受完整且已冻结的同版本数据库。")
        if row and row["version"] > VERSION:
            raise RuntimeError("数据库版本高于应用，禁止降级启动。")
        if row and row["version"] == VERSION and row["platform"] == store.cfg.platform:
            missing = set(Base.metadata.tables) - tables
            if missing:
                raise RuntimeError("数据库缺少表，请用备份核查后再启动。")
            return
        if store.cfg.platform and not explicit and (tables or not store.sqlite or not store.cfg.embedded):
            raise RuntimeError("请先备份、停止旧写入并运行 python -m backend.migrate upgrade。")
        # MySQL DDL commits independently. Mark the target private before the first ALTER.
        Schema.__table__.create(con, checkfirst=True)
        if not row:
            con.execute(Schema.__table__.insert().values(
                id=1, version=0, initialized=False, frozen=False, platform=store.cfg.platform))
        else:
            con.execute(Schema.__table__.update().where(Schema.id == 1).values(
                version=0, platform=store.cfg.platform))
        if not store.sqlite:
            con.commit()
        for table, columns in ADDITIONS.items():
            if table not in tables:
                continue
            have = {c["name"] for c in inspect(con).get_columns(table)}
            for name, ddl in columns.items():
                if name not in have:
                    con.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")
                    if checkpoint:
                        checkpoint(table, name)
        Base.metadata.create_all(con)
        for index in Chat.__table__.indexes:
            index.create(bind=con, checkfirst=True)
        if not con.scalar(select(ProjectBudget.project).where(ProjectBudget.project == "_local")):
            con.execute(ProjectBudget.__table__.insert().values(project="_local"))
        problems = validate(con)
        if problems:
            raise RuntimeError("历史关系不一致，请核查备份：" + json.dumps(problems))
        con.execute(Schema.__table__.update().where(Schema.id == 1).values(version=VERSION))


def validate(con):
    """No message text leaves this consistency check."""
    chats, runs, events = Chat.__table__, Run.__table__, Event.__table__
    host = runs.alias("host")
    submissions = Submission.__table__
    queries = {
        "missing_chat": select(runs.c.id).where(~select(chats.c.id).where(chats.c.id == runs.c.sid).exists()),
        "wrong_host": select(runs.c.id).where(runs.c.host.is_not(None), ~select(host.c.id).where(
            host.c.id == runs.c.host, host.c.sid == runs.c.sid).exists()),
        "wrong_active": select(chats.c.id).where(chats.c.active.is_not(None), ~select(runs.c.id).where(
            runs.c.id == chats.c.active, runs.c.sid == chats.c.id, runs.c.host == runs.c.id).exists()),
        "orphan_event": select(events.c.sid).where(~select(chats.c.id).where(
            chats.c.id == events.c.sid).exists()),
        "wrong_event_run": select(events.c.sid).where(events.c.rid.is_not(None), ~select(runs.c.id).where(
            runs.c.id == events.c.rid, runs.c.sid == events.c.sid).exists()),
        "bad_submission": select(submissions.c.sid).where(~select(runs.c.id).where(
            runs.c.id == submissions.c.run_id, runs.c.sid == submissions.c.sid).exists()),
        "event_gap": select(chats.c.id).where(
            (chats.c.cursor != select(func.count()).select_from(events).where(
                events.c.sid == chats.c.id).scalar_subquery()) |
            (chats.c.cursor != select(func.coalesce(func.max(events.c.seq), 0)).where(
                events.c.sid == chats.c.id).scalar_subquery())),
        "queue_order": select(runs.c.sid).where(runs.c.status == "queued").group_by(runs.c.sid).having(
            (func.min(runs.c.position) != 1) | (func.count() != func.count(func.distinct(runs.c.position))) |
            (func.max(runs.c.position) != func.count())),
    }
    return {key: 1 for key, stmt in queries.items() if con.execute(stmt.limit(1)).first()}


def report(store):
    with store.engine.connect() as con:
        counts = {table.name: con.scalar(select(func.count()).select_from(table))
                  for table in (Chat.__table__, Run.__table__, Submission.__table__, Event.__table__)}
        counts["unassigned"] = con.scalar(select(func.count(Chat.id)).where(Chat.project.is_(None)))
        counts["quarantined_events"] = con.scalar(select(func.count(Event.seq)).where(
            Event.schema_version == 1, Event.export_pending.is_(True)))
        return dict(counts=counts, discrepancies=validate(con))


def adopt(store, assignments):
    """An operator provides explicit (chat, project, owner) mappings after checking backup and identity."""
    from .identity import audit
    if not store.cfg.platform:
        raise ValueError("需要启用项目模式。")
    with store.tx() as db:
        for item in assignments:
            chat = db.get(Chat, item["session_id"], with_for_update=True)
            pid, uid = item["project_id"], item["owner_id"]
            member = db.get(Member, (pid, uid))
            user = db.get(User, uid)
            if (not chat or not user or not user.active or not member or "member" not in member.roles
                    or (chat.project and (chat.project, chat.owner_id) != (pid, uid))):
                raise ValueError("只允许为未认领记录指定现有项目的有效成员。")
            if chat.project:
                continue
            chat.project, chat.owner_id = pid, uid
            for run in db.scalars(select(Run).where(Run.sid == chat.id)):
                run.requested_by = uid
                run.auth_version, run.account_version = member.version, user.version
                if run.status in {"pending", "running", "guiding", "written", "echoed", "rejected"}:
                    run.status, run.ready = "unknown", False
                    run.error = "迁移前未结束，禁止自动重发。"
                    chat.paused = True
                if run.status == "queued":
                    chat.paused = True
            chat.active = chat.claim = chat.worker = chat.expires = None
            chat.stopping = False
            audit(db, "operator", pid, "history_assigned", chat.id, owner=uid)


def backup_sqlite(store, dest):
    if not store.sqlite or not store.engine.url.database:
        raise ValueError("此命令仅备份本机 SQLite。MySQL 请使用独立一致性备份。")
    from contextlib import closing
    dest.touch(mode=0o600, exist_ok=False)
    with closing(sqlite3.connect(store.engine.url.database)) as source, closing(sqlite3.connect(dest)) as copy:
        source.backup(copy)
        if copy.execute("PRAGMA integrity_check").fetchone() != ("ok",):
            raise RuntimeError("备份未通过完整性检查。")


def main():
    from .config import Settings
    from .store import Store
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["upgrade", "check", "assign", "backup"])
    parser.add_argument("--file", type=Path)
    opts = parser.parse_args()
    store = Store(Settings.read())
    try:
        if opts.action in ("assign", "backup") and not opts.file:
            parser.error("需要 --file")
        if opts.action == "backup":
            backup_sqlite(store, opts.file)
            return
        if opts.action == "upgrade":
            initialize(store, explicit=True)
        if opts.action == "assign":
            store.initialize()
            adopt(store, json.loads(opts.file.read_bytes()))
        data = report(store)
        print(json.dumps(data, ensure_ascii=False, indent=2))
        if data["discrepancies"]:
            raise SystemExit(1)
    finally:
        store.engine.dispose()


if __name__ == "__main__":
    main()
