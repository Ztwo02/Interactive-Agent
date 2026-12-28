"""Two real uvicorn listeners. No browser, model or remote database is required."""
import asyncio
from contextlib import asynccontextmanager
from dataclasses import replace
import json
import os
import socket
from uuid import uuid4

import httpx2
import pytest
import uvicorn

from backend.dispatch import Dispatcher
from backend.main import create_app
from backend.store import Store
from platform_helpers import ROOT, P, seed, session, settings, user


@asynccontextmanager
async def listener(cfg):
    server = uvicorn.Server(uvicorn.Config(create_app(cfg), log_level="error", access_log=False))
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    task = asyncio.create_task(server.serve(sockets=[sock]))
    try:
        async with asyncio.timeout(8):
            while not server.started:
                if task.done():
                    await task
                await asyncio.sleep(.02)
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        await asyncio.wait_for(task, 10)
        sock.close()


@pytest.mark.skipif(os.getenv("IA_PI_TESTS") != "1", reason="Requires temporary loopback listeners")
async def test_replay_cross_api_and_live_revoke(tmp_path):
    cfg = replace(settings(tmp_path), origin="")
    _, password = seed(cfg)
    with session(cfg, ("owner",password)) as admin:
        uid, pw = user(admin)
        async with listener(cfg) as a, listener(cfg) as b:
            async with httpx2.AsyncClient(trust_env=False, timeout=8) as client:
                entry = await client.post(a+ROOT+"/auth/login", headers={"Origin":a},
                                          json={"login":"lin", "password":pw})
                headers = {"Origin":a, "X-IA-CSRF":entry.json()["csrf"]}
                sid = (await client.post(a+P+"/sessions", json={}, headers=headers)).json()["id"]
                path = P+"/sessions/"+sid
                await client.post(a+path+"/messages", json={"text":"first"},
                                  headers={**headers, "Idempotency-Key":uuid4().hex})
                store = Store(cfg)
                d = Dispatcher(store)
                job = d.claim("pod")
                for i in range(309):
                    d.emit(job,job.rid,"delta",{"text":str(i)})
                ids = []
                async with client.stream("GET",a+path+"/stream") as stream:
                    async for line in stream.aiter_lines():
                        if line.startswith("id: "):
                            ids.append(int(line[4:]))
                        if len(ids) == 27:
                            break
                async with client.stream("GET",b+path+"/stream?after=5",
                                         headers={"Last-Event-ID":str(ids[-1])}) as stream:
                    async for line in stream.aiter_lines():
                        if line.startswith("id: "):
                            ids.append(int(line[4:]))
                            if len(ids) == 311:
                                assert admin.put(P+"/members/"+uid, json={"roles":[], "version":1}).status_code == 200
                        elif line=="event: revoked":
                            break
                    else:
                        raise AssertionError("Expected an explicit revocation")
                assert ids == list(range(1,312))
                assert (await client.get(a+path+"/events")).status_code == 404
                store.engine.dispose()
