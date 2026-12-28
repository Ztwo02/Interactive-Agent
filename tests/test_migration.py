"""Build an isolated v1 database with pending work. No checkout, old executable or real chats needed."""
from dataclasses import replace
from pathlib import Path
from secrets import token_urlsafe
from uuid import uuid4

import pytest
from sqlalchemy import select, text

from backend.dispatch import Dispatcher
from backend.identity import bootstrap
from backend.migrate import adopt, backup_sqlite, initialize, report
from backend.store import Store

from platform_helpers import P, disposable, session


DDL = [
    "CREATE TABLE ia_chats (id VARCHAR(36) PRIMARY KEY, title VARCHAR(160), version INTEGER, "
    "`cursor` INTEGER, active VARCHAR(36), claim VARCHAR(36), worker VARCHAR(96), expires DOUBLE, "
    "paused BOOLEAN, stopping BOOLEAN, updated DOUBLE)",
    "CREATE TABLE ia_runs (id VARCHAR(36) PRIMARY KEY, sid VARCHAR(36), host VARCHAR(36), claim VARCHAR(36), "
    "worker VARCHAR(96), created DOUBLE, started DOUBLE, kind VARCHAR(12), status VARCHAR(16), "
    "priority VARCHAR(4), position INTEGER, after_id VARCHAR(36), dispatched BOOLEAN, ready BOOLEAN, "
    "text TEXT, answer TEXT, error VARCHAR(256), input_tokens INTEGER, output_tokens INTEGER)",
    "CREATE TABLE ia_events (sid VARCHAR(36), seq INTEGER, export_pending BOOLEAN, rid VARCHAR(36), "
    "host VARCHAR(36), worker VARCHAR(96), kind VARCHAR(32), data JSON, created DOUBLE, PRIMARY KEY(sid,seq))",
    "CREATE TABLE ia_submissions (sid VARCHAR(36), key_digest VARCHAR(64), fingerprint VARCHAR(64), "
    "run_id VARCHAR(36), PRIMARY KEY(sid,key_digest))",
]


def old_store(store):
    sid, a, b, c = [str(uuid4()) for _ in range(4)]
    with store.engine.begin() as con:
        for ddl in DDL:
            con.execute(text(ddl))
        con.execute(text("INSERT INTO ia_chats VALUES (:sid,'retained',4,2,:rid,'claim','old',1,0,0,2)"),
                    dict(sid=sid,rid=a))
        for n, rid in enumerate((a, b, c)):
            con.execute(text("INSERT INTO ia_runs VALUES (:rid,:sid,:host,NULL,NULL,:n,1,:kind,:st,"
                             "NULL,:pos,NULL,0,0,:body,'',NULL,NULL,NULL)"), dict(
                sid=sid, rid=rid, host=None if n else rid, n=n+1, kind="queue" if n else "message",
                st="queued" if n else "running", pos=n or None, body=f"secret-{n}"))
        for n in range(1,3):
            con.execute(text("INSERT INTO ia_events VALUES (:sid,:seq,1,:rid,:rid,'old','delta',"
                             "'{\"text\": \"legacy\"}',1)"), dict(sid=sid,rid=a,seq=n))
        con.execute(text("INSERT INTO ia_submissions VALUES (:sid,'old-key','original',:rid)"), dict(sid=sid,rid=a))
    return sid, a, b, c


@pytest.fixture
def old(tmp_path):
    with disposable(tmp_path) as cfg:
        store = Store(cfg)
        try:
            yield store, old_store(store)
        finally:
            store.engine.dispose()


def test_midway_restart_quarantine_and_explicit_assignment(old, tmp_path):
    store, (sid,a,b,c) = old
    if store.sqlite:
        copy = tmp_path/"backup.sqlite"
        backup_sqlite(store,copy)
        assert copy.is_file()
        with pytest.raises(FileExistsError):
            backup_sqlite(store,copy)
    with pytest.raises(RuntimeError):
        store.initialize()

    def crash(table, column):
        if column == "project_id":
            raise InterruptedError("upgrade stopped")

    with pytest.raises(InterruptedError):
        initialize(store, explicit=True, checkpoint=crash)
    initialize(store, explicit=True)
    initialize(store, explicit=True)
    assert report(store) == dict(counts=dict(ia_chats=1, ia_runs=3, ia_submissions=1, ia_events=2,
                                              unassigned=1, quarantined_events=2), discrepancies={})
    secret = token_urlsafe(24)
    owner = bootstrap(store,"admin","A",secret)
    with session(store.cfg,("admin",secret)) as cli:
        assert not cli.get(P+"/sessions").json()["items"]
        assert cli.get(f"{P}/sessions/{sid}").status_code == 404
        assert Dispatcher(store).claim("new") is None
        Dispatcher(store).expire()
        with pytest.raises(ValueError):
            adopt(store, [dict(session_id=sid,project_id="other",owner_id=owner)])
        assignments = [dict(session_id=sid,project_id="orders",owner_id=owner)]
        adopt(store,assignments)
        adopt(store,assignments)
        snap = cli.get(f"{P}/sessions/{sid}").json()
        assert snap["cursor"] == 2 and snap["queue"] == [b,c] and snap["paused"]
        assert snap["runs"][0]["id"] == a and snap["runs"][0]["status"] == "unknown"
        assert Dispatcher(store).claim("new") is None
        assert [e["id"] for e in cli.get(f"{P}/sessions/{sid}/events").json()["items"]] == [1,2]
        assert cli.post(f"{P}/sessions/{sid}/queue/resume", json={"version":4}).status_code == 422
        assert cli.post(f"{P}/sessions/{sid}/queue/resume",
                        json={"version":4,"review":"已确认旧实例关闭"}).status_code == 200
        assert Dispatcher(store).claim("new").rid == b
    legacy = Store(replace(store.cfg,platform=False))
    try:
        with pytest.raises(RuntimeError, match="旧工作区"):
            legacy.initialize()
    finally:
        legacy.engine.dispose()
    if store.sqlite:
        restored = Store(replace(store.cfg,database=f"sqlite:///{copy}"))
        initialize(restored,explicit=True)
        assert not report(restored)["discrepancies"]
        with restored.engine.connect() as db:
            assert db.scalar(text("SELECT fingerprint FROM ia_submissions"))=="original"
            assert db.scalar(text("SELECT active FROM ia_chats")) == a
        restored.engine.dispose()
