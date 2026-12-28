"""The model, tool and worker fail independently. No case may fabricate a success."""
import asyncio
from contextlib import asynccontextmanager
import json
import os
import socket
import shlex
import shutil
from ipaddress import ip_address
from types import SimpleNamespace

from aiohttp import web
import pytest

from backend import private_bridge
from backend.catalog import sample_tools
from backend.config import Settings
from backend.dispatch import Dispatcher
from backend.models import ModelAttempt
from backend.providers import Gateway
from backend.store import Store
from backend.transport import Mailbox
from backend.worker import execute
from backend.toolbox import ToolError

from sqlalchemy import select


def test_duplicate_workload_is_an_explicit_question():
    targets = [SimpleNamespace(id="a", deployment="order-api", aliases=["订单服务"]),
               SimpleNamespace(id="b", deployment="order-api", aliases=["订单服务"])]
    box = sample_tools(targets)
    assert "选择" in box.plan("r", "查一下订单服务。")
    assert box.proof.clarify["r"] == ["a", "b"]


async def test_model_cannot_choose_among_ambiguous_targets():
    targets = [SimpleNamespace(id="a", deployment="order-api", aliases=[]),
               SimpleNamespace(id="b", deployment="order-api", aliases=[])]
    box = sample_tools(targets)
    box.plan("r", "检查 order-api")
    with pytest.raises(ToolError, match="目标"):
        await box.invoke("r", "ops_inspect", dict(target="a"))


async def live(tmp_path, url, *, tools=None, prompt="你好"):
    store = Store(Settings(f"sqlite:///{tmp_path / 'test.db'}", mode="pi", model="fixture",
                           gateway=Gateway("PRIVATE", "", url, "fixture", True), timeout=45))
    store.initialize()
    mailbox = Mailbox(store.cfg)
    try:
        sid = store.create("停机")["id"]
        store.submit(sid, "1", {"text": prompt})
        d = Dispatcher(store)
        await execute(d, d.claim("pod-1"), mailbox, tools=tools or sample_tools([]))
        with store.tx(False) as db:
            rows = list(db.scalars(select(ModelAttempt)))
        return store.snapshot(sid)["runs"][0], rows, store.events(sid)
    finally:
        await mailbox.close()
        store.engine.dispose()


pi = pytest.mark.skipif(os.getenv("IA_PI_TESTS") != "1", reason="Opt-in Pi transport")


@pi
async def test_connection_refused_no_public_fallback(monkeypatch, tmp_path):
    addresses = []
    python_connections = []
    connect = socket.socket.connect
    pi = shutil.which(os.getenv("IA_PI_BIN", "pi"))
    trace = tmp_path / "pi-hosts.txt"
    probe = tmp_path / "trace.cjs"
    wrapper = tmp_path / "test-pi"
    # Only instrument this test's child. Record destinations, never headers or message text.
    probe.write_text("""
const net = require("node:net"), fs = require("node:fs");
const original = net.Socket.prototype.connect;
net.Socket.prototype.connect = function(...args) {
  const first = Array.isArray(args[0]) ? args[0][0] : args[0];
  const host = first?.host || (typeof args[1] === "string" ? args[1] : "localhost");
  if (!first?.path) fs.appendFileSync(""" + json.dumps(str(trace)) + """, host + "\\n");
  return original.apply(this, args);
};""")
    wrapper.write_text("#!/bin/sh\nNODE_OPTIONS=\"--require=" + str(probe)
                       + "\" exec " + shlex.quote(pi) + " \"$@\"\n")
    wrapper.chmod(0o700)
    monkeypatch.setenv("IA_PI_BIN", str(wrapper))

    def python_connect(sock, address):
        if isinstance(address, tuple):
            python_connections.append(address[0])
        return connect(sock, address)

    monkeypatch.setattr(socket.socket, "connect", python_connect)
    original = private_bridge.internal_client

    @asynccontextmanager
    async def observe(url, **kwargs):
        addresses.append(url)
        async with original(url, **kwargs) as client:
            yield client

    monkeypatch.setattr(private_bridge, "internal_client", observe)
    monkeypatch.setenv("DASHSCOPE_API_KEY", "unused")
    monkeypatch.setenv("IA_PROVIDER", "deepseek")
    with socket.socket() as bound:
        bound.bind(("127.0.0.1", 0))  # No listener, deterministic ECONNREFUSED.
        url = f"http://127.0.0.1:{bound.getsockname()[1]}/v1"
        r, attempts, _ = await live(tmp_path, url)
    assert addresses == [url]
    assert python_connections and all(ip_address(ip).is_loopback for ip in python_connections)
    node_connections = trace.read_text().splitlines()
    assert node_connections and set(node_connections) <= {"127.0.0.1", "localhost", "::1"}
    assert r["status"] == "failed" and "内网模型" in r["error"]
    assert len(attempts) == 1 and attempts[0].outcome == "not_sent"
    assert attempts[0].metering == "confirmed" and r["input_tokens"] == 0


@pi
@pytest.mark.parametrize("mode", ["omitted", "truncated", "unsupported", "loop", "redirect"])
async def test_private_failure_boundaries(mode, tmp_path):
    calls = []

    async def handle(request):
        calls.append(await request.json())
        if mode == "redirect":
            raise web.HTTPFound("/must-not-follow")
        body = {"role": "assistant", "content": "fake statement"}
        if mode == "loop":
            body = {"role": "assistant", "tool_calls": [
                {"index": 0, "type": "function", "id": f"id{len(calls)}",
                 "function": {"name": "knowledge_search", "arguments": '{"query":"Redis"}'}}]}
        def fragment(delta, reason=None):
            return "data: " + json.dumps({"id": "fake", "model": "fixture", "object": "chat.completion.chunk",
                "choices": [{"index": 0, "delta": delta, "finish_reason": reason}]}) + "\n\n"
        text = fragment(body)
        if mode != "truncated":
            text += fragment({}, "tool_calls" if mode == "loop" else "stop") + "data: [DONE]\n\n"
        return web.Response(body=text.encode(), content_type="text/event-stream")

    server = web.Application()
    server.router.add_post("/v1/chat/completions", handle)
    runner = web.AppRunner(server, access_log=None)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", 0).start()
    try:
        box = sample_tools([])
        box.model_turns = 3
        r, attempts, events = await live(tmp_path, f"http://127.0.0.1:{runner.addresses[0][1]}/v1", tools=box,
                                         prompt="查运维手册回答" if mode == "unsupported" else "你好")
    finally:
        await runner.cleanup()
    assert len(attempts) == len(calls) == (3 if mode == "loop" else 1)
    assert all(a.metering == "unknown" and a.input_tokens is None for a in attempts)
    assert r["status"] == ("done" if mode == "omitted" else "failed")
    if mode == "unsupported":
        assert "fake statement" not in str(events) + str(r)
        assert "依据" in r["answer"]
    if mode == "loop":
        assert "上限" in r["error"]
        assert any(e["kind"] == "tool_completed" and e["data"]["status"] == "error" for e in events)
