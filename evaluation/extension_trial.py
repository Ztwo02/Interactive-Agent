"""Run one short private request against real Pi. The window is an isolated exercise fixture."""
import argparse
import asyncio
from dataclasses import replace
import json
import os
from pathlib import Path
from secrets import token_urlsafe
from tempfile import TemporaryDirectory
from uuid import uuid4

from aiohttp import web
from fastapi.testclient import TestClient

from backend.cluster import inventory
from backend.config import Settings
from backend.dispatch import Dispatcher
from backend.identity import bootstrap
from backend.main import create_app
from backend.migrate import initialize
from backend.store import Store
from backend.transport import Mailbox
from backend.worker import execute
from evaluation.window_mcp import service


async def run(case, path):
    cfg = Settings.read()
    if not cfg.platform or not cfg.gateway or not cfg.gateway.private or cfg.restore:
        raise ValueError("Only a private model may be used")
    if not any(t.id == "order-test" and not t.writable for t in inventory("orders")):
        raise ValueError("Register the read-only order-test service first")
    cfg = replace(cfg, data_dir=str(path), database=f"sqlite:///{path / 'test.db'}", embedded=False,
                  origin="https://trial.internal", redis="", kafka="", timeout=75)
    private = Store(cfg)
    initialize(private, explicit=True)
    password = token_urlsafe(24)
    bootstrap(private,"operator","测试成员",password,examples=True)
    private.engine.dispose()
    log = []
    runner = web.AppRunner(service("order-test","closed",calls=log),access_log=None)
    await runner.setup()
    await web.TCPSite(runner,"127.0.0.1",0).start()
    mailbox = Mailbox(cfg)
    try:
        profile=path/"reviewed.json"
        profile.write_text(json.dumps([{"project":"orders","skills":["triage-restarts"],
            "maintenance":{"endpoint":f"http://127.0.0.1:{runner.addresses[0][1]}/mcp","targets":["order-test"]}}]))
        os.environ["IA_CAPABILITIES_FILE"]=str(profile)
        with TestClient(create_app(cfg),base_url=cfg.origin,headers={"Origin":cfg.origin}) as client:
            login=client.post("/api/v2/auth/login",json={"login":"operator","password":password})
            login.raise_for_status()
            client.headers["X-IA-CSRF"]=login.json()["csrf"]
            base="/api/v2/projects/orders"
            sid=client.post(base+"/sessions",json={"title":"工具验收"}).json()["id"]
            route=base+"/sessions/"+sid
            question={"mcp":"查 order-test 维护窗口，只答是否开放。",
                      "skill":"按手册排查 order-test 频繁重启的原因。只做诊断，用一句话回答。"}[case]
            rid=client.post(route+"/messages",json={"text":question},
                            headers={"Idempotency-Key":str(uuid4())}).json()["run_id"]
            dispatcher=Dispatcher(client.app.state.store)
            job=dispatcher.claim("reader")
            assert job.rid==rid
            await execute(dispatcher,job,mailbox)
            result=client.get(route).json()["runs"][0]
            tools=[t["name"] for t in result["tools"] if t["status"]=="ok"]
            record={"case":case,"run":rid,"status":result["status"],"answer":result["answer"],
                    "calls":[c["method"] for c in log],"tools":tools,"attempts":len(result["attempts"])}
            print(json.dumps(record,ensure_ascii=False))
            assert record["status"]=="done" and not client.get(base+"/changes").json()["items"]
            if case=="mcp":
                assert tools==["maintenance_window"] and record["calls"].count("tools/call")==1
                assert any(term in record["answer"] for term in ("不","关闭","未","否"))
            else:
                assert {"ops_inspect","knowledge_search"}<=set(tools) and not log
                assert all(t["evidence"].get("skill")=="triage-restarts" for t in result["tools"])
    finally:
        await runner.cleanup()
        await mailbox.close()


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("case",choices=("mcp","skill"))
    args=parser.parse_args()
    os.environ["IA_PRIVATE_MAX_TOKENS"]="160"
    with TemporaryDirectory() as d:
        asyncio.run(run(args.case,Path(d)))
