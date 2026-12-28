"""Live four-input test with a barrier on the first real read. The barrier never supplies a result."""
from __future__ import annotations

import argparse
import asyncio
from dataclasses import replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from sqlalchemy import select

from backend.catalog import sample_tools
from backend.config import Settings
from backend.dispatch import Dispatcher
from backend.ledger import detail
from backend.models import ModelAttempt, ToolCall
from backend.store import Store
from backend.transport import Mailbox
from backend.worker import execute


async def scenario(store, sid, *, factory=sample_tools):
    worker = Dispatcher(store)
    other = Dispatcher(store)
    mailbox = Mailbox(store.cfg)
    ids = {}

    def submit(letter, body, **fields):
        ids[letter] = store.submit(sid, str(uuid4()), dict(text=body, **fields))["id"]
        return ids[letter]

    submit("A", "先查订单服务运维手册，再核对订单服务现场能否从2个副本扩容到3个。仅做诊断。")
    job = worker.claim("worker-a/process-1")
    assert job.rid == ids["A"] and other.claim("worker-b/process-2") is None
    box = factory()
    gate = asyncio.Event()
    injected = False

    async def first_call(rid, args, impl):
        nonlocal injected
        if not injected:
            injected = True
            submit("C", "再把结论概括成一句话。", target_run_id=rid, priority="next")
            submit("B", "前面的核查都要完成，只需要诊断报告，不做变更。", target_run_id=rid, priority="now")
            submit("D", "查交付指南，排队是否产生模型消耗？一句话回答。")
            assert other.claim("worker-b/process-2") is None
            for _ in range(400):
                events = store.events(sid)
                if sum(e["kind"] == "written" for e in events) == 2:
                    gate.set()
                    break
                await asyncio.sleep(.02)
        await asyncio.wait_for(gate.wait(), 8)
        return await impl(rid, args)

    for name, tool in list(box.tools.items()):
        box.tools[name] = replace(tool, handler=lambda rid, args, impl=tool.handler: first_call(rid, args, impl))
    try:
        await execute(worker, job, mailbox, tools=box)
        next_job = other.claim("worker-b/process-2")
        if next_job:
            assert next_job.rid == ids["D"]
            await execute(other, next_job, mailbox, tools=factory())
    finally:
        await mailbox.close()
    snap = store.snapshot(sid)
    events = []
    while True:
        batch = store.events(sid, events[-1]["id"] if events else 0)
        if not batch:
            break
        events.extend(batch)
    with store.tx(False) as db:
        attempts = [detail(a) for a in db.scalars(select(ModelAttempt).where(
            ModelAttempt.run_id.in_(list(ids.values()))).order_by(ModelAttempt.created))]
        tools = [dict(step_id=a.step_id, tool=a.name, rid=a.run_id, status=a.status)
                 for a in db.scalars(select(ToolCall).where(ToolCall.run_id.in_(list(ids.values()))))]
    stages = [e for e in events if e["kind"] != "delta"]
    return dict(inputs=ids, runs=snap["runs"], events=stages, attempts=attempts, tools=tools)


def check(result):
    ids = result["inputs"]
    assert set(ids) == set("ABCD")
    events = result["events"]
    assert [e["run_id"] for e in events if e["kind"] == "echo"] == [ids[k] for k in "ABCD"]
    assert [e["run_id"] for e in events if e["kind"] == "promoted"] == [ids["D"]]
    flags = {e["run_id"]: e for e in events if e["kind"] == "claimed"}
    assert set(flags) == {ids["A"], ids["D"]}
    assert max(e["id"] for e in events if e["kind"] == "written") < min(
        e["id"] for e in events if e["kind"] == "tool_completed")
    assert {t["tool"] for t in result["tools"] if t["rid"] in (ids["A"], ids["B"])
            and t["status"] == "ok"} == {"knowledge_search", "ops_inspect"}
    assert {a["run_id"] for a in result["attempts"]} == set(ids.values())
    for run in result["runs"]:
        assert run["status"] == "done", run["error"]
        host = ids["D"] if run["id"] == ids["D"] else ids["A"]
        assert run["host_run_id"] == host and run["worker_id"] == flags[host]["worker_id"]
        charges = [a for a in result["attempts"] if a["run_id"] == run["id"]]
        assert run["input_tokens"] == sum(x["input_tokens"] for x in charges)
        assert run["output_tokens"] == sum(x["output_tokens"] for x in charges)


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    cfg = Settings.read()
    if not cfg.platform or not cfg.gateway.private:
        raise SystemExit("需要指定内网模型。")
    with TemporaryDirectory() as directory:
        # A disposable single-tenant protocol harness, never the operator's platform database.
        store = Store(replace(cfg, platform=False, database="sqlite:///" + directory + "/test.db",
                              redis="", kafka=""))
        store.initialize()
        try:
            result = await scenario(store, store.create("试验")["id"])
        finally:
            store.engine.dispose()
    with Path(args.out).open("x") as file:
        json.dump(result, file, ensure_ascii=False, indent=2)
    print([(r["kind"], r["priority"], r["status"], r["input_tokens"]) for r in result["runs"]])
    check(result)
    print("PASS", len(result["attempts"]), "requests", len(result["tools"]), "real reads")


if __name__ == "__main__":
    asyncio.run(main())
