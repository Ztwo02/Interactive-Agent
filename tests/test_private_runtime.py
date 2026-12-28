"""Protocol tests use a synthetic model endpoint. The opt-in live lab uses actual inference."""
import asyncio
import json
import os

from aiohttp import web
import pytest

from backend.config import Settings
from backend.pi_engine import PiEngine
from backend.private_bridge import token_counts
from backend.private_net import private_url
from backend.providers import Gateway
from backend.toolbox import Question, Target, ToolError, Toolbox


def test_private_gateway_does_not_inherit_cloud_settings(monkeypatch):
    for name in list(os.environ):
        if name.startswith("IA_"):
            monkeypatch.delenv(name)
    monkeypatch.setenv("IA_PLATFORM", "1")
    monkeypatch.setenv("DASHSCOPE_API_KEY", "never-use-me")
    monkeypatch.setenv("IA_PI_BASE_URL", "https://api.deepseek.com")
    monkeypatch.setenv("IA_PRIVATE_MODEL_URL", "http://127.0.0.1:11434/v1")
    monkeypatch.setenv("IA_MODEL", "qwen3:8b")
    cfg = Settings.read()
    assert cfg.mode == "pi" and cfg.platform and cfg.gateway.private
    assert cfg.gateway.key == "" and cfg.gateway.base_url.endswith(":11434/v1")
    monkeypatch.setenv("IA_PROVIDER", "deepseek")
    with pytest.raises(ValueError):
        Settings.read()


@pytest.mark.parametrize("url", ["http://10.0.0.4:1024", "https://8.8.8.8/", "https://example.org",
                                  "https://user@my-service.internal", "https://127.0.0.1/a?key=x",
                                  "https://test.svc/../../x", "http://localhost:123\\@example.org"])
def test_private_url(url):
    with pytest.raises(ValueError):
        private_url(url)


async def test_repetition_timeout_and_schema():
    async def answer(rid, args):
        if args.query == "slow":
            await asyncio.sleep(.3)
        return {"response": "ok"}
    t = Toolbox(max_calls=6)
    t.add("lookup", "按词查询", Question, answer, timeout=.03)
    for name, args in [("bad", {}), ("lookup", {"query": "q", "project": "x"}), ("lookup", {"query": "slow"})]:
        with pytest.raises(ToolError):
            await t.invoke("a", name, args)
    for _ in range(2):
        assert await t.invoke("a", "lookup", {"query": "q"})
    with pytest.raises(ToolError, match="重复"):
        await t.invoke("a", "lookup", {"query": "q"})
    with pytest.raises(ToolError, match="上限"):
        await t.invoke("a", "lookup", {"query": "new"})
    assert token_counts({"completion_tokens": 0, "prompt_tokens": 0})["input_tokens"] is None


def chunk(i, **args):
    return {"id": f"chatcmpl-{i}", "object": "chat.completion.chunk", "created": 12345,
            "model": "local-test", "choices": [{"index": 0, **args}]}


def tool_message(i, name, arguments):
    return [chunk(i, delta={"role": "assistant", "tool_calls": [
        {"id": f"call_{i}", "index": 0, "type": "function",
         "function": {"name": name, "arguments": json.dumps(arguments)}}]}),
        chunk(i, delta={}, finish_reason="tool_calls")]


@pytest.mark.skipif(os.getenv("IA_PI_TESTS") != "1", reason="Pi & ephemeral loopback ports")
@pytest.mark.parametrize("guide", [False, True])
async def test_native_pi_loop_does_not_finish_on_tool_use(guide):
    calls, events, tools = [], [], []
    control = asyncio.Queue()
    allowed = asyncio.Event()

    async def handle(request):
        body = await request.json()
        assert request.headers["Authorization"] == "Bearer only-upstream-may-see"
        assert request.headers["X-Request-ID"]
        i = len(calls)
        calls.append(body)
        if i == 0:
            frames = tool_message(i, "knowledge_search", {"query": "order"})
        elif i == 1:
            frames = tool_message(i, "ops_inspect", {"target": "order"})
        else:
            frames = [chunk(i, delta={"role": "assistant", "content": f"answer{i}"}),
                      chunk(i, delta={}, finish_reason="stop")]
        frames.append(dict(chunk(i), choices=[], usage=dict(prompt_tokens=100+i, completion_tokens=5)))
        text = "".join("data: " + json.dumps(x) + "\n\n" for x in frames) + "data: [DONE]\n\n"
        return web.Response(body=text.encode(), content_type="text/event-stream")

    async def tool(rid, args):
        tools.append((rid, args.model_dump()))
        if guide and len(tools) == 1:
            for id_, priority in [("c", "next"), ("b", "now")]:
                control.put_nowait({"run_id": id_, "text": "same", "priority": priority})
            await asyncio.wait_for(allowed.wait(), 8)
        return {"value": "observed-service-data"}

    async def emit(rid, kind, data):
        events.append((rid, kind, data))
        if kind == "written" and len([1 for _, k, _ in events if k == "written"]) == 2:
            allowed.set()

    server = web.Application()
    server.router.add_post("/v1/chat/completions", handle)
    runner = web.AppRunner(server)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", 0).start()
    try:
        gateway = Gateway("PRIVATE", "only-upstream-may-see",
                          "http://127.0.0.1:" + str(runner.addresses[0][1]) + "/v1", "local-test", True)
        registry = Toolbox()
        registry.add("knowledge_search", "查手册", Question, tool)
        registry.add("ops_inspect", "查服务", Target, tool)
        engine = PiEngine("local-test", gateway, registry)
        await asyncio.wait_for(engine.run("a", "检查订单", [], control, emit), 30)
    finally:
        await runner.cleanup()
    assert [r for r, _, in tools] == (["a", "b"] if guide else ["a", "a"])
    assert {t["function"]["name"] for t in calls[0]["tools"]} == {"knowledge_search", "ops_inspect"}
    assert "observed-service-data" in json.dumps(calls[1]["messages"])
    assert "only-upstream-may-see" not in repr(events)
    assert [r for r,k,v in events if k=="model_finished"] == (
        ["a", "b", "b", "c"] if guide else ["a", "a", "a"])
    assert [r for r,k,v in events if k=="result"] == (["b", "c"] if guide else ["a"])
    assert [v["input_tokens"] for r,k,v in events if k=="model_finished"] == list(range(100, 100+len(calls)))
    assert len({v["attempt_id"] for r,k,v in events if k=="model_started"}) == len(calls)
    assert sum(k=="tool_completed" for _,k,v in events) == 2
