"""Per-job loopback adapter. Pi receives a short-lived capability, never a model or cluster key."""
from __future__ import annotations

import asyncio
from collections import Counter
from contextlib import asynccontextmanager
import json
import os
import secrets
import time
from uuid import uuid4

from aiohttp import web, ClientError, ClientConnectorError, ConnectionTimeoutError

from .private_net import internal_client
from .providers import Gateway
from .toolbox import ToolError


def token_counts(usage):
    def unsigned(value):
        return value if type(value) is int and value >= 0 else None
    cached = (usage.get("prompt_tokens_details") or {}).get("cached_tokens")
    inp, out = unsigned(usage.get("prompt_tokens")), unsigned(usage.get("completion_tokens"))
    if not (inp or out):
        inp = out = None
    return dict(input_tokens=inp, output_tokens=out, cache_read=unsigned(cached))


class PrivateBridge:
    def __init__(self, gateway, tools):
        self.gateway, self.tools = gateway, tools
        self.secret = secrets.token_urlsafe(32)
        self.session = None
        self.turns = Counter()
        self.pending = {}
        self.current = {}
        self.closed = False
        self.fault = {}
        self._inference = asyncio.Lock()
        self.max_tokens = max(32, min(1024, int(os.getenv("IA_PRIVATE_MAX_TOKENS", "1024"))))

    @asynccontextmanager
    async def listen(self):
        app = web.Application(client_max_size=3 * 1024 * 1024)
        app.router.add_post("/v1/chat/completions", self.model)
        app.router.add_post("/tool", self.tool)
        runner = web.AppRunner(app, access_log=None, shutdown_timeout=1)
        await runner.setup()
        try:
            site = web.TCPSite(runner, "127.0.0.1", 0)
            await site.start()
            self.url = "http://127.0.0.1:" + str(runner.addresses[0][1])
            yield Gateway("IA_BRIDGE_SECRET", self.secret, self.url + "/v1", self.gateway.model)
        finally:
            self.closed = True
            await runner.cleanup()

    def authorize(self, request):
        auth = request.headers.get("authorization", "")
        if self.closed or not secrets.compare_digest(auth.encode(), ("Bearer " + self.secret).encode()):
            raise web.HTTPForbidden()

    async def identify(self, body):
        # The input is echoed over RPC. HTTP and stdout can arrive in either order.
        prompt = next((m.get("content") for m in reversed(body.get("messages", []))
                       if m.get("role") == "user"), None)
        if isinstance(prompt, list):
            prompt = "".join(part.get("text", "") for part in prompt if part.get("type") == "text")
        if not isinstance(prompt, str) or not self.session:
            raise web.HTTPForbidden()
        item = self.session.by_text.get(prompt)
        if item is None:
            raise web.HTTPForbidden()
        async with asyncio.timeout(5):
            await item.acknowledged.wait()
        if self.session.owner != item or item.done or self.closed:
            raise web.HTTPConflict()
        return item

    async def model(self, request):
        self.authorize(request)
        try:
            async with self._inference:
                body = await request.json()
                names = [t["function"]["name"] for t in body.get("tools") or []]
                if (sorted(names) != sorted(self.tools.tools)
                        or body.get("model") != self.gateway.model or not body.get("stream")):
                    if self.session.owner:
                        self.fault[self.session.owner.rid] = "tool_contract"
                    raise web.HTTPForbidden()
                item = await self.identify(body)
                rid = item.rid
                self.turns[rid] += 1
                if self.turns[rid] > self.tools.model_turns:
                    self.fault[rid] = "turn_limit"
                    raise web.HTTPBadRequest()
                step = self.current.get(rid) or str(uuid4())
                self.current[rid] = step
                attempt = str(uuid4())
                body["max_tokens"] = min(int(body.get("max_tokens") or self.max_tokens), self.max_tokens)
                body["temperature"] = 0.1
                body["stream_options"] = {"include_usage": True}
                encoded = json.dumps(body, ensure_ascii=False).encode()
                budget = len(encoded) + body["max_tokens"]
                await self.session.emit(rid, "model_started", dict(
                    step_id=step, attempt_id=attempt, model=self.gateway.model,
                    tools=names, reserve=budget))
                return await self.forward(request, rid, step, attempt, encoded)
        except web.HTTPException:
            raise
        except Exception:
            if self.session.owner:
                self.fault.setdefault(self.session.owner.rid, "request_denied")
            raise web.HTTPForbidden() from None

    async def forward(self, request, rid, step, attempt, payload):
        url = self.gateway.base_url
        headers = {"Content-Type": "application/json", "X-Request-ID": attempt}
        if self.gateway.key:
            headers["Authorization"] = "Bearer " + self.gateway.key
        started = time.monotonic()
        usage, outcome, response = {}, "unknown", None
        try:
            async with internal_client(url, ca=self.gateway.ca, timeout=180) as client:
                async with client.post(url + "/chat/completions", data=payload,
                                       headers=headers, allow_redirects=False) as upstream:
                    if upstream.status != 200 or upstream.content_type != "text/event-stream":
                        outcome = "rejected"
                        self.fault[rid] = "private_unavailable"
                        raise web.HTTPBadRequest()
                    response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
                    await response.prepare(request)
                    async for line in upstream.content:
                        if self.closed:
                            raise asyncio.CancelledError()
                        if line.startswith(b"data:"):
                            frame = line[5:].strip()
                            if frame == b"[DONE]":
                                outcome = "complete"
                                break
                            chunk = json.loads(frame)
                            if chunk.get("usage"):
                                usage = chunk["usage"]
                        await response.write(line)
        except (OSError, ClientError, TimeoutError, ValueError) as exc:
            if isinstance(exc, (ClientConnectorError, ConnectionTimeoutError)):
                outcome = "not_sent"
            self.fault[rid] = "private_unavailable"
            if response is None:
                # The upstream may have accepted the request. Do not invite a transport retry.
                raise web.HTTPBadRequest() from None
        finally:
            await self.session.emit(rid, "model_finished", dict(
                step_id=step, attempt_id=attempt, outcome=outcome,
                duration_ms=int((time.monotonic()-started)*1000), **token_counts(usage)))
        if outcome != "complete":
            self.fault[rid] = "stream_incomplete"
            if request.transport:
                request.transport.close()
            return response
        # Settle the ledger before Pi can announce completion or invoke a tool.
        await response.write(b"data: [DONE]\n\n")
        await response.write_eof()
        return response

    def finish_step(self, rid, blocks):
        step = self.current.pop(rid, None)
        for block in blocks:
            if block.get("type") == "toolCall":
                key = block["id"]
                if not step or not key or key in self.pending:
                    raise RuntimeError("Unattributed tool")
                self.pending[key] = (rid, step, block["name"])

    async def tool(self, request):
        self.authorize(request)
        data = await request.json()
        call = data["id"]
        async with asyncio.timeout(5):
            while call not in self.pending and not self.closed:
                await asyncio.sleep(.01)
        binding = self.pending.pop(call, None)
        if not binding or binding[2] != data.get("name") or self.closed:
            raise web.HTTPForbidden()
        rid, step, name = binding
        meta = dict(step_id=step, tool_call_id=call, tool=name)
        start = time.monotonic()
        await self.session.emit(rid, "tool_started", meta.copy())
        evidence = {}
        if skill := self.tools.skills.get(rid):
            evidence["skill"] = skill
        try:
            result = await self.tools.invoke(rid, name, data["args"])
            output = {"result": result}
            if self.tools.missing(rid):
                output["result"] = dict(result, remaining_evidence=sorted(self.tools.missing(rid)))
            if name in {"knowledge_search", "knowledge_open"}:
                evidence["references"] = [x["reference"] for x in result.get("sources", [])]
                if result.get("mode"):
                    evidence["mode"] = result["mode"]
            if name in {"ops_inspect", "ops_check_scale", "change_preview"}:
                evidence["observation"] = result.get("observation")
            if name == "change_preview" and result.get("preview"):
                evidence["preview_id"] = result["preview"]["id"]
            if name == "maintenance_window":
                evidence["window"] = result["window"]
        except ToolError as exc:
            output = {"error": str(exc)}
        await self.session.emit(rid, "tool_completed", dict(
            **meta, duration_ms=int((time.monotonic()-start)*1000),
            status="error" if "error" in output else "ok",
            **({"evidence": evidence} if evidence else {}),
            **({"error":output["error"]} if "error" in output else {})))
        return web.json_response(output)
