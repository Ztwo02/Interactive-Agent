"""A fresh Pi RPC session per host Run, pinned to one Worker."""
from __future__ import annotations

import asyncio
import json
import os
import tempfile
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from uuid import uuid4

from .engine import Stopped, _history_prompt
from .providers import Gateway, failure_code
from .private_bridge import PrivateBridge
from .toolbox import SYSTEM, Toolbox

_COMMANDS = {"now": "steer", "next": "follow_up"}


def _configure(folder: Path, model: str, gateway: Gateway | None = None) -> dict:
    gateway = gateway or Gateway.read()
    if not gateway.key or not model or model.startswith(("-", "!", "@")):
        raise ValueError("Invalid model")
    agent = folder / "agent"
    agent.mkdir(mode=0o700)
    provider = {
        "api": "openai-completions",
        "baseUrl": gateway.base_url,
        "apiKey": "$" + gateway.key_name,
        "models": [{"id": model, "compat": {
            "supportsStore": False, "supportsDeveloperRole": False,
            "maxTokensField": "max_tokens", "supportsUsageInStreaming": True,
        }}],
    }
    (agent / "models.json").write_text(
        json.dumps({"providers": {"gateway": provider}}), encoding="utf-8",
    )
    (agent / "settings.json").write_text(json.dumps({
        "steeringMode": "one-at-a-time", "followUpMode": "one-at-a-time",
        "retry": {"enabled": False}, "compaction": {"enabled": False},
    }), encoding="utf-8")
    keep = {"PATH", "LANG", "LC_ALL", "SYSTEMROOT", "SystemRoot", "WINDIR"}
    env = {k: os.environ[k] for k in keep if k in os.environ}
    env.update({k: str(folder) for k in ("HOME", "USERPROFILE", "TMP", "TEMP", "TMPDIR")})
    env.update(PI_CODING_AGENT_DIR=str(agent), PI_OFFLINE="1")
    env[gateway.key_name] = gateway.key
    return env


async def _launch(folder: Path, model: str, gateway: Gateway | None = None, bridge=None):
    env = _configure(folder, model, gateway)
    options = ["--no-tools"]
    prompt = "你是对话助手。请用用户的语言作答，忽略每条输入开头的消息编号，不要复述编号。"
    if bridge:
        prompt = SYSTEM
        if bridge.tools.tools:
            options = ["--no-builtin-tools", "--tools", ",".join(bridge.tools.tools),
                       "-e", str(Path(__file__).with_name("trusted_tools.mjs"))]
            env["IA_TOOL_CHANNEL"] = bridge.url + "/tool"
            env["IA_TOOL_SPECS"] = json.dumps(bridge.tools.specs(), ensure_ascii=False)
    return await asyncio.create_subprocess_exec(
        os.environ.get("IA_PI_BIN") or "pi", "--mode", "rpc", "--offline",
        "--no-session", "--no-mcp", "--no-skills", "--no-extensions", *options,
        "--no-prompt-templates", "--no-themes", "--no-context-files",
        "--provider", "gateway", "--model", model,
        "--system-prompt", prompt, env=env, cwd=folder,
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL, limit=8 * 1024 * 1024,
    )


async def _send(process, record):
    process.stdin.write((json.dumps(record, ensure_ascii=False) + "\n").encode())
    await asyncio.wait_for(process.stdin.drain(), 5)


async def _close(process):
    process.stdin.close()
    # Drain remaining stdout so a noisy child cannot block Process.wait().
    try:
        await asyncio.wait_for(process.communicate(), 1)
    except TimeoutError:
        with suppress(ProcessLookupError):
            process.kill()
        await process.communicate()


def _text(message):
    parts = message.get("content", "")
    if isinstance(parts, str):
        return parts
    return "".join(p["text"] for p in parts if p.get("type") == "text")


@dataclass
class _Input:
    rid: str
    method: str
    text: str
    priority: str | None
    accepted: bool = False
    echoed: bool = False
    done: bool = False
    acknowledged: asyncio.Event = field(default_factory=asyncio.Event)


class _Session:
    def __init__(self, process, emit, bridge=None):
        self.bridge = bridge
        if bridge:
            bridge.session = self
        self.process, self.emit = process, emit
        self.requests: dict[str, _Input] = {}
        self.by_text: dict[str, _Input] = {}
        self.owner: _Input | None = None
        self.streamed = False
        self.host_failed = False
        self.tool_ids = set()
        self.between_steps = False

    async def submit(self, rid: str, text: str, priority: str | None = None, *, question=None):
        if rid in self.requests:
            return
        command = "prompt" if priority is None else _COMMANDS.get(priority)
        if not command:
            await self.emit(rid, "rejected", {})
            return
        # Pi echoes the user content, not the RPC command ID. A fresh marker
        # disambiguates identical prompts and keeps ! and / out of command position.
        if self.bridge:
            hint = self.bridge.tools.plan(rid, question or text)
            if hint:
                text += f"\n[取证要求] {hint}"
        body = f"[消息编号 {uuid4().hex}]\n{text}"
        item = _Input(rid, command, body, priority)
        self.requests[rid] = self.by_text[body] = item
        await _send(self.process, {"id": rid, "type": command, "message": body})

    async def accepted(self, item):
        if not item.accepted:
            item.accepted = True
            if item.priority is None:
                await self.emit(item.rid, "ready", {})
            else:
                await self.emit(item.rid, "written", {"priority": item.priority})

    async def response(self, record):
        item = self.requests.get(record.get("id"))
        if not item or record.get("command") != item.method:
            raise RuntimeError("Unexpected RPC response")
        disposition = (record.get("data") or {}).get("disposition")
        expected = "started" if item.priority is None else "queued"
        if record.get("success") is True and disposition == expected:
            await self.accepted(item)
        elif (item.priority is not None and not item.accepted and not item.done
              and (record.get("success") is False or disposition == "handled")):
            item.done = True
            await self.emit(item.rid, "rejected", {})
        else:
            raise RuntimeError("RPC prompt rejected")

    async def echo(self, message):
        item = self.by_text.get(_text(message))
        if not item or item.done or item.echoed or (self.owner and not self.between_steps):
            raise RuntimeError("Ambiguous or foreign Pi echo")
        if self.owner:
            if self.tool_ids:
                raise RuntimeError("Previous tools still running")
            self.owner.done = True
            await self.emit(self.owner.rid, "continued", {"by_run_id": item.rid})
        self.between_steps = False
        await self.accepted(item)
        self.owner = item
        item.echoed = True
        self.streamed = False
        await self.emit(item.rid, "echo", {})
        item.acknowledged.set()

    async def finish_message(self, message):
        if not self.owner:
            raise RuntimeError("Missing echoed prompt")
        item = self.owner
        step_id = None
        if self.bridge:
            step_id = self.bridge.current.get(item.rid)
            body = message.get("content", [])
            blocks = body if isinstance(body, list) else []
            self.bridge.finish_step(item.rid, blocks)
            if message.get("stopReason") == "toolUse":
                if not any(b.get("type") == "toolCall" for b in blocks):
                    raise RuntimeError("Empty Pi tool step")
                self.between_steps = True
                self.streamed = False
                return
            proof = self.bridge.tools.proof
            if message.get("stopReason") == "stop" and proof and item.rid in proof.warnings:
                self.streamed = True
                await self.emit(item.rid, "delta", {"text": proof.warnings[item.rid],"step_id": step_id})
            elif message.get("stopReason") == "stop" and self.bridge.tools.missing(item.rid):
                self.bridge.fault[item.rid] = "evidence_missing"
                self.streamed = True
                await self.emit(item.rid, "delta", {"text": "缺少本次查询所需的有效依据，暂时无法确认。",
                                                    "step_id": step_id})
            if proof and item.rid in proof.clarify and message.get("stopReason") == "stop":
                options = "、".join(proof.clarify[item.rid])
                self.streamed = True
                await self.emit(item.rid, "delta", {"text": f"请先选择要查询的目标编号：{options}。",
                                                    "step_id": step_id})
        failed = message.get("stopReason") != "stop"
        # A later guide can succeed after a failed host, or fail independently.
        # Its result must not replace the outcome of the original input.
        if item.priority is None:
            self.host_failed = failed
        content = _text(message)
        if content and not self.streamed and not failed:
            await self.emit(item.rid, "delta", {"text": content, **({"step_id": step_id} if step_id else {})})
        usage = message.get("usage") or {}
        # Pi initializes every counter to zero even if the gateway omitted usage.
        known = any(isinstance(usage.get(k), int) and usage[k] > 0
                    for k in ("input", "output", "cacheRead", "cacheWrite"))
        result = {
            "subtype": "error_during_execution" if failed else "success",
            "is_error": failed,
            "input_tokens": usage.get("input") if known else None,
            "output_tokens": usage.get("output") if known else None,
        }
        if failed and (code := failure_code(str(message.get("errorMessage", "")))):
            result["error_code"] = code
        if self.bridge:
            # The bridge counts actual requests, even if a terminal Pi message is lost.
            result["step_id"] = step_id
            result["input_tokens"] = result["output_tokens"] = None
            if item.rid in self.bridge.fault:
                result["error_code"] = self.bridge.fault[item.rid]
                result["is_error"] = True
                result["subtype"] = "error_during_execution"
                self.host_failed = self.host_failed or item.priority is None
        await self.emit(item.rid, "result", result)
        item.done = True
        self.owner = None
        self.between_steps = False

    async def receive(self, record):
        kind = record.get("type")
        if kind == "response":
            await self.response(record)
        elif kind == "message_end":
            message = record["message"]
            if message.get("role") == "user":
                await self.echo(message)
            elif message.get("role") == "assistant":
                await self.finish_message(message)
        elif kind == "tool_execution_start":
            self.tool_ids.add(record["toolCallId"])
        elif kind == "tool_execution_end":
            call = record["toolCallId"]
            self.tool_ids.discard(call)
            if self.bridge and call in self.bridge.pending:
                rid, step, name = self.bridge.pending.pop(call)
                await self.emit(rid, "tool_rejected", dict(
                    step_id=step, tool_call_id=call, tool=name, status="invalid"))
        elif kind == "message_update":
            change = record["assistantMessageEvent"]
            if change["type"] == "text_delta" and change.get("delta"):
                if not self.owner:
                    raise RuntimeError("No owner for delta")
                if self.bridge and self.bridge.tools.missing(self.owner.rid):
                    return False
                if (self.bridge and self.bridge.tools.proof and
                        (self.owner.rid in self.bridge.tools.proof.clarify or
                         self.owner.rid in self.bridge.tools.proof.warnings)):
                    return False
                self.streamed = True
                data = {"text": change["delta"]}
                if self.bridge and self.owner.rid in self.bridge.current:
                    data["step_id"] = self.bridge.current[self.owner.rid]
                await self.emit(self.owner.rid, "delta", data)
        elif kind == "agent_settled":
            if (record.get("aborted") or self.host_failed or self.tool_ids
                    or (self.bridge and (self.bridge.pending or self.bridge.current))
                    or any(not v.done for v in self.requests.values())):
                raise RuntimeError("Incomplete Pi turn")
            return True
        return False

    async def drive(self, control):
        incoming = asyncio.create_task(self.process.stdout.readline())
        action = asyncio.create_task(control.get())
        try:
            while True:
                done, _ = await asyncio.wait({incoming, action}, return_when=asyncio.FIRST_COMPLETED)
                if action in done and action.result().get("stop"):
                    with suppress(Exception):
                        await _send(self.process, {"type": "abort"})
                    raise Stopped
                if incoming in done:
                    line = incoming.result()
                    if not line:
                        raise RuntimeError("Pi closed before agent_settled")
                    if await self.receive(json.loads(line)):
                        if action in done and action.result()["run_id"] not in self.requests:
                            await self.emit(action.result()["run_id"], "rejected", {})
                        return
                    incoming = asyncio.create_task(self.process.stdout.readline())
                if action in done:
                    item = action.result()
                    await self.submit(item["run_id"], item["text"], item["priority"])
                    action = asyncio.create_task(control.get())
        finally:
            for task in (incoming, action):
                task.cancel()
            await asyncio.gather(incoming, action, return_exceptions=True)


class PiEngine:
    def __init__(self, model: str, gateway: Gateway | None = None, tools: Toolbox | None = None):
        self.model = model
        self.gateway = gateway
        self.tools = tools or Toolbox()

    async def run(self, run_id: str, text: str, history: list[dict],
                  control: asyncio.Queue, emit: Callable) -> None:
        if self.gateway and self.gateway.private:
            bridge = PrivateBridge(self.gateway, self.tools)
            async with bridge.listen() as local:
                await self._run(run_id, text, history, control, emit, local, bridge)
        else:
            if self.tools.tools:
                raise ValueError("受控工具需要内网模型。")
            await self._run(run_id, text, history, control, emit, self.gateway)

    async def _run(self, run_id, text, history, control, emit, gateway, bridge=None):
        try:
            with tempfile.TemporaryDirectory(prefix="interactive-pi-") as folder:
                process = await _launch(Path(folder), self.model, gateway, bridge)
                session = _Session(process, emit, bridge)
                try:
                    context = _history_prompt(text, history)
                    if bridge and bridge.tools.instruction:
                        context = bridge.tools.instruction + "\n本次任务：" + context
                    await session.submit(run_id, context, question=text)
                    await session.drive(control)
                except Stopped:
                    raise
                except Exception:
                    for item in session.requests.values():
                        if item.priority and not item.echoed and not item.done:
                            await emit(item.rid, "unknown", {})
                    raise
                finally:
                    await _close(process)
        except Stopped:
            raise
        except Exception:
            raise RuntimeError("Pi 未正常完成，请检查 Pi 安装、模型配置和运行记录。") from None
