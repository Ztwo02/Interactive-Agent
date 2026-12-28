"""A deliberately narrow, read-only MCP client. No discovery or client-side capabilities."""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
import json
from pathlib import Path
import re
from typing import Literal
from uuid import uuid4

from pydantic import Field, model_validator

from .private_net import internal_client, private_url
from .toolbox import Args, ToolError

VERSION = "2025-11-25"
SERVER = {"name": "ia-window", "version": "1.0.0"}
NAME = "maintenance_window"
# A locally reviewed wire contract. Never forward the remote tool list to Pi.
SPEC = {
    "name": NAME,
    "description": "Read the current maintenance window for a single registered test service.",
    "inputSchema": {
        "type": "object", "required": ["target"], "additionalProperties": False,
        "properties": {"target": {"type": "string", "pattern": "^[a-z][a-z0-9-]{0,47}$"}},
    },
    "outputSchema": {
        "type": "object", "required": ["target", "state", "sampled_at"],
        "additionalProperties": False,
        "properties": {
            "target": {"type": "string", "pattern": "^[a-z][a-z0-9-]{0,47}$"},
            "state": {"type": "string", "enum": ["open", "closed", "unknown"]},
            "sampled_at": {"type": "string", "format": "date-time"},
        },
    },
    "annotations": {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False},
}
INVALID = "内网工具定义或协议已变化，请管理员重新审核。"
MAX_BODY = 32768


class WindowConfig(Args):
    endpoint: str
    targets: list[str] = Field(min_length=1, max_length=48)
    token_file: str | None = None
    ca: str | None = None

    @model_validator(mode="after")
    def check(self):
        private_url(self.endpoint)
        if self.endpoint.startswith("https:") and not self.token_file:
            raise ValueError("Internal service requires a dedicated identity")
        if len(set(self.targets)) != len(self.targets) or not all(
                re.fullmatch(r"[a-z][a-z0-9-]{0,47}", t) for t in self.targets):
            raise ValueError("Invalid targets")
        return self


class WindowQuery(Args):
    target: str = Field(pattern=r"^[a-z][a-z0-9-]{0,47}$")


class WindowResult(WindowQuery):
    state: Literal["open", "closed", "unknown"]
    sampled_at: str = Field(max_length=40)

    @model_validator(mode="after")
    def recent(self):
        at = datetime.fromisoformat(self.sampled_at)
        if at.tzinfo is None or abs((at - datetime.now(timezone.utc)).total_seconds()) > 120:
            raise ValueError("No recent evidence")
        return self


def checked_json(raw):
    def unique(pairs):
        data = dict(pairs)
        if len(data) != len(pairs):
            raise ValueError("Duplicate field")
        return data
    return json.loads(raw, object_pairs_hook=unique)


async def packet(response):
    # One request per POST, a single correlated reply. Ignore comments and heartbeats.
    size = 0
    body = bytearray()
    if response.content_type == "application/json":
        async for chunk in response.content.iter_chunked(2048):
            body.extend(chunk)
            if len(body) > MAX_BODY:
                raise ToolError(INVALID)
        return checked_json(body)
    if response.content_type != "text/event-stream":
        raise ToolError(INVALID)
    async for raw in response.content:
        size += len(raw)
        if size > MAX_BODY:
            raise ToolError(INVALID)
        line = raw.rstrip(b"\r\n")
        if not line and body:
            return checked_json(body)
        if line.startswith(b"data:") and (data := line[5:].lstrip()):
            body.extend(data + b"\n")
        elif line and not line.startswith((b":", b"event:", b"id:", b"retry:", b"data:")):
            raise ToolError(INVALID)
    raise ToolError(INVALID)


async def query(config: WindowConfig, target: str, check: Callable[[], Awaitable[None]]):
    """Only a public test target ID is sent. No chat, identity, other tools or resources."""
    if target not in config.targets:
        raise ToolError("未开放这个目标的维护窗口。")
    headers = {"Accept": "application/json, text/event-stream", "Accept-Encoding": "identity"}
    if config.token_file:
        token = Path(config.token_file).read_text().strip()
        if not re.fullmatch(r"[!-~]{8,4096}", token):
            raise ToolError("工具服务身份不可用。")
        headers["Authorization"] = "Bearer " + token
    async with internal_client(config.endpoint, ca=config.ca, timeout=4) as client:
        async def rpc(method, params=None):
            request = {"jsonrpc": "2.0", "method": method}
            if params is not None:
                request.update(id=str(uuid4()), params=params)
            async with client.post(config.endpoint, json=request, headers=headers,
                                   allow_redirects=False, auto_decompress=False) as response:
                if response.headers.get("Content-Encoding", "identity") != "identity":
                    raise ToolError(INVALID)
                if response.headers.get("Mcp-Session-Id"):
                    # This profile only accepts stateless providers.
                    raise ToolError(INVALID)
                if params is None and response.status == 202:
                    return
                if params is None or response.status != 200:
                    raise ToolError("内网维护窗口服务不可用或拒绝访问。")
                result = await packet(response)
                if (not isinstance(result, dict) or set(result) != {"jsonrpc", "id", "result"}
                        or result["jsonrpc"] != "2.0" or result["id"] != request["id"]
                        or not isinstance(result["result"], dict)):
                    raise ToolError(INVALID)
                return result["result"]

        await check()
        hello = await rpc("initialize", {
            "protocolVersion": VERSION, "capabilities": {},
            "clientInfo": {"name": "interactive-agent", "version": "1.0.0"},
        })
        if (hello != {"protocolVersion": VERSION, "serverInfo": SERVER,
                      "capabilities": {"tools": {"listChanged": False}}}):
            raise ToolError(INVALID)
        headers["MCP-Protocol-Version"] = VERSION
        await rpc("notifications/initialized")
        offered = await rpc("tools/list", {})
        # Compare canonical JSON so booleans and numeric values are not interchangeable.
        if json.dumps(offered, sort_keys=True) != json.dumps({"tools": [SPEC]}, sort_keys=True):
            raise ToolError(INVALID)
        await check()
        response = await rpc("tools/call", {"name": NAME, "arguments": {"target": target}})
        if (response.get("isError", False) is not False or not isinstance(response.get("content"), list)
                or set(response) - {"content", "structuredContent", "isError"}):
            raise ToolError(INVALID)
        # Never use arbitrary MCP content strings, links, resources or annotations as instructions.
        try:
            data = WindowResult.model_validate(response.get("structuredContent"))
        except ValueError:
            raise ToolError("维护窗口返回值不合法或采样已过期。") from None
        if data.target != target:
            raise ToolError("维护窗口的目标与本次请求不一致。")
        await check()
        return {"window": data.model_dump()}
