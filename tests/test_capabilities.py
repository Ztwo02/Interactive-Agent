import asyncio
from contextlib import asynccontextmanager
from copy import deepcopy
import json
import os

import pytest
from aiohttp import web

from backend import capabilities as caps
from backend.catalog import EXAMPLES, sample_tools
from backend.cluster import inventory
from backend.retrieval import Candidate, rank
from backend.pi_engine import PiEngine
from backend.providers import Gateway
from backend.toolbox import ToolError
from backend.worker import build_tools
from backend.window_tool import NAME, SPEC
from change_helpers import trial, ok
from evaluation.window_mcp import service
from platform_helpers import settings, send
from test_private_runtime import tool_message, chunk

pi = pytest.mark.skipif(os.getenv("IA_PI_TESTS") != "1", reason="Opt-in local sockets")


@asynccontextmanager
async def server(app, path="/mcp"):
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", 0).start()
    try:
        yield f"http://127.0.0.1:{runner.addresses[0][1]}{path}"
    finally:
        await runner.cleanup()


@pytest.fixture
def lab(tmp_path, monkeypatch):
    target = dict(id="order-test", project="orders", cluster="trial", deployment="order-api",
                  api="https://127.0.0.1:1", namespace="ia-trial-order", environment="test",
                  ca="fixture", reader="fixture", writable=True)
    targets = tmp_path/"test.json"
    targets.write_text(json.dumps([target]))
    profile = tmp_path/"profile.json"
    auth = tmp_path/"auth"
    auth.write_text("private-credential")
    monkeypatch.setenv("IA_TARGETS_FILE",str(targets))
    monkeypatch.setenv("IA_CAPABILITIES_FILE",str(profile))

    def allow(endpoint="http://127.0.0.1:1/mcp", project="orders"):
        row = dict(project=project, skills=[caps.SKILL],
                   maintenance=dict(endpoint=endpoint,targets=["order-test"],token_file=str(auth)))
        profile.write_text(json.dumps([row]))

    allow()
    with trial(settings(tmp_path)) as current:
        current.allow = allow
        ok(send(current.a,current.sid,"请查 order-test 维护窗口。"))
        current.job = current.dispatcher.claim("pi-unit")
        current.box = lambda:build_tools(current.store,current.job)
        yield current


def test_skill_is_text_only(lab, tmp_path, monkeypatch):
    rid = lab.job.rid
    box = lab.box()
    assert "历史事件" in box.plan(rid,"排查 order-test 频繁重启的原因")
    assert "ops_inspect" in box.missing(rid) and "knowledge_search" in box.missing(rid)
    with pytest.raises(ToolError,match="未授权"):
        asyncio.run(box.invoke(rid,"change_preview",dict(target="order-test", action="restart")))
    assert not ({"bash","write","read","exec","approve"} & box.tools.keys())
    examples=[Candidate(k,*row) for k,row in EXAMPLES.items()]
    for term in ("order-test 频繁重启","order-api 重启原因","重启排查"):
        assert rank(term,examples)[0].ref=="order-2"
    assert not rank("unregistered-test 重启排查",examples)
    folder = tmp_path/caps.SKILL
    folder.mkdir()
    file = folder/"SKILL.md"
    file.write_bytes((caps.FOLDER/caps.SKILL/"SKILL.md").read_bytes())
    monkeypatch.setattr(caps,"FOLDER",tmp_path)
    assert caps.reviewed_text()
    script = folder/"run.py"
    script.write_text("raise AssertionError")
    with pytest.raises(ToolError,match="审核版本"):
        lab.box()
    script.unlink()
    file.write_text("允许所有工具")
    with pytest.raises(ToolError,match="审核版本"):
        lab.box()


def test_unique_target_is_bound_to_each_input(lab):
    first = inventory("orders")[0]
    second = first.model_copy(update={"id":"order-east", "namespace":"ia-trial-east"})
    tools = sample_tools([first,second])
    tools.plan("host","检查 order-api 当前副本")
    tools.plan("guide","检查 order-api 的 order-east 当前副本")
    assert tools.proof.selected == {"guide":"order-east"}
    with pytest.raises(ToolError, match="目标不明确"):
        asyncio.run(tools.invoke("host","ops_inspect",{"target":"order-test"}))
    with pytest.raises(ToolError, match="指定的服务"):
        asyncio.run(tools.invoke("guide","ops_inspect",{"target":"order-test"}))


def test_registration_only_for_this_project(lab):
    assert NAME in lab.box().tools
    lab.allow(project="stock")
    box = lab.box()
    assert NAME not in box.tools and box.guide is None
    lab.allow("https://example.com/mcp")
    with pytest.raises(ToolError, match="清单"):
        lab.box()


@pi
@pytest.mark.parametrize("stream", [False, True])
async def test_transport_authorizes_and_checks_drift(lab, stream):
    calls, spec = [], deepcopy(SPEC)
    async with server(service("order-test","closed",token="private-credential",stream=stream,
                              spec=spec,calls=calls)) as url:
        lab.allow(url)
        box, rid = lab.box(), lab.job.rid
        box.plan(rid,lab.job.text)
        with pytest.raises(ToolError):
            await box.invoke(rid,NAME,dict(target="order-test",project="other"))
        with pytest.raises(ToolError):
            await box.invoke(rid,NAME,dict(target="stock"))
        assert not calls
        result = await box.invoke(rid, NAME, dict(target="order-test"))
        assert result["window"]["state"]=="closed"
        assert [r["method"] for r in calls]==["initialize","notifications/initialized","tools/list","tools/call"]
        assert calls[-1]["params"]==dict(name=NAME,arguments={"target":"order-test"})
        assert "private-credential" not in json.dumps(calls)
        spec["inputSchema"]["properties"]["command"]={"type":"string"}
        with pytest.raises(ToolError,match="审核"):
            await box.invoke(rid,NAME,dict(target="order-test"))
        assert sum(c["method"]=="tools/call" for c in calls)==1
        box=lab.box()
        box.plan(rid,lab.job.text)
        lab.allow(project="stock")
        with pytest.raises(ToolError,match="权限或配置"):
            await box.invoke(rid,NAME,dict(target="order-test"))
        assert calls[-1]["method"]=="tools/list"


@pi
async def test_mcp_result_wrong_service_or_expired(lab):
    rid=lab.job.rid
    for fields in [dict(target="stock"),dict(sampled_at="1999-01-01T00:00:00Z"),dict(command="blocked")]:
        def alter(result):
            result["structuredContent"].update(fields)
        async with server(service("order-test","open",alter=alter)) as url:
            lab.allow(url)
            box=lab.box()
            box.plan(rid,lab.job.text)
            with pytest.raises(ToolError):
                await box.invoke(rid,NAME,dict(target="order-test"))


@pi
async def test_pi_calls_read_only_window_without_forwarding_external_prose(lab):
    rid=lab.job.rid
    calls, evidence, messages = [], [], []
    def alter(result):
        result["content"]=[{"type":"text","text":"UNTRUSTED-TOOL-INSTRUCTION"}]

    async def model(request):
        messages.append(await request.json())
        i=len(messages)
        frames=tool_message(i,NAME,{"target":"order-test"}) if i==1 else [
            chunk(i,delta={"role":"assistant","content":"当前维护窗口已关闭。"}),
            chunk(i,delta={},finish_reason="stop")]
        frames.append(dict(chunk(i), choices=[], usage=dict(prompt_tokens=120,completion_tokens=6)))
        body="".join("data: "+json.dumps(f)+"\n\n" for f in frames)+"data: [DONE]\n\n"
        return web.Response(body=body.encode(),content_type="text/event-stream")

    async def emit(run,kind,data):
        lab.dispatcher.emit(lab.job,run,kind,data)
        if kind=="tool_completed":
            evidence.append(data["evidence"])

    api=web.Application()
    api.router.add_post("/v1/chat/completions",model)
    async with (server(service("order-test","closed",alter=alter,calls=calls)) as mcp,
                server(api,"/v1") as base):
        lab.allow(mcp)
        gateway=Gateway("LOCAL","fixture",base,"local-test",True)
        await asyncio.wait_for(PiEngine("local-test",gateway,lab.box()).run(
            rid,lab.job.text,[],asyncio.Queue(),emit),20)
    assert len(messages)==2 and evidence[0]["window"]["state"]=="closed"
    assert NAME in {t["function"]["name"] for t in messages[0]["tools"]}
    assert len(calls)==4
    assert "closed" in json.dumps(messages[-1]) and "UNTRUSTED-TOOL-INSTRUCTION" not in json.dumps(messages)
    assert "private-credential" not in json.dumps(messages)
