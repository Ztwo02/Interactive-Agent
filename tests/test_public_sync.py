"""Public fetch and private import are independently authenticated and constrained."""
import asyncio
from dataclasses import asdict
import os
from types import SimpleNamespace

import aiohttp
from aiohttp import web
import pytest

from backend import sync_client, sync_service
from backend.public_git import Refused, Unavailable, Denied
from backend.sync_protocol import Ref
from test_capabilities import server


@pytest.fixture
def env(tmp_path, monkeypatch):
    for key in list(os.environ):
        if key.startswith("IA_") or key in ("GITHUB_TOKEN","GH_TOKEN","DEEPSEEK_API_KEY","DASHSCOPE_API_KEY"):
            monkeypatch.delenv(key)
    secret = tmp_path/"token"
    secret.write_text("u" * 50)
    monkeypatch.setenv("IA_SYNC_TOKEN_FILE",str(secret))
    monkeypatch.setenv("IA_NETWORK","standard")
    return SimpleNamespace(repository="Ztwo02/Interactive-Agent",branch="main",directory="docs",
                           revision=None, name="private", project="not-exported",id="internal-only")


def test_no_public_fetch_in_isolated_or_mixed_environment(env, monkeypatch):
    assert set(Ref.fields(env)) == {"repository","branch","directory","revision"}
    monkeypatch.setenv("IA_SYNC_URL","https://api.github.com")
    with pytest.raises(Unavailable):
        asyncio.run(sync_client.fetch_snapshot(env))
    monkeypatch.setenv("IA_DATABASE_URL","mysql://private")
    with pytest.raises(RuntimeError):
        sync_service.service()
    monkeypatch.delenv("IA_DATABASE_URL")
    monkeypatch.setenv("IA_NETWORK","isolated")
    with pytest.raises(Refused):
        sync_service.service()
    with pytest.raises(Refused):
        asyncio.run(sync_client.fetch_snapshot(env))


@pytest.mark.skipif(os.getenv("IA_PI_TESTS") != "1", reason="opt-in local sockets")
def test_wire_contract(env, monkeypatch):
    seen=[]
    async def fetch(s):
        seen.append(asdict(s))
        if s.revision=="d"*40:
            raise Denied()
        if s.revision=="e"*40:
            raise Unavailable()
        return "a"*40, None if s.revision else {"docs/a.md":b"Approved public docs"}
    monkeypatch.setattr(sync_service,"github_snapshot",fetch)
    async def exercise():
        async with server(sync_service.service(), "") as url:
            monkeypatch.setenv("IA_SYNC_URL",url)
            path=url+"/v1/snapshot"
            fields=Ref.fields(env)
            async with aiohttp.ClientSession() as client:
                async with client.post(path,json=fields) as response:
                    assert response.status==401
                for fields2 in ({"url":"https://example.org"}, {"repository":"unknown/repo"},
                                {"branch":"other"}, {"revision":"private"}, {"project":"internal"},
                                {"directory":"docs/.."}, {"repository":False}):
                    async with client.post(path, json=fields | fields2,
                            headers={"Authorization":sync_service.authorization()}) as response:
                        assert response.status==400
            assert not seen
            assert await sync_client.fetch_snapshot(env)==("a"*40,{"docs/a.md":b"Approved public docs"})
            assert seen==[fields]
            env.revision="a"*40
            assert await sync_client.fetch_snapshot(env)==(env.revision,None)
            for rev,exc in (("e",Unavailable),("d",Denied)):
                env.revision=rev*40
                with pytest.raises(exc):
                    await sync_client.fetch_snapshot(env)
        async def bad(request):
            if request.path=="/v1/snapshot":
                raise web.HTTPTemporaryRedirect("/leak")
            seen.append("redirect")
            return web.Response(status=410)
        app=web.Application()
        app.router.add_route("*","/{path:.*}",bad)
        async with server(app,"") as url:
            monkeypatch.setenv("IA_SYNC_URL",url)
            with pytest.raises(Unavailable):
                await sync_client.fetch_snapshot(env)
            assert "redirect" not in seen
    asyncio.run(exercise())
