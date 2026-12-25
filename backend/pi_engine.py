"""A fresh, tool-free Pi RPC session per host Run, pinned to one Worker."""
from __future__ import annotations

import asyncio
import json
import os
import tempfile
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from .engine import Stopped, _history_prompt
from .providers import Gateway, failure_code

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


async def _launch(folder: Path, model: str, gateway: Gateway | None = None):
    return await asyncio.create_subprocess_exec(
        os.environ.get("IA_PI_BIN") or "pi", "--mode", "rpc", "--offline",
        "--no-session", "--no-tools", "--no-skills", "--no-extensions",
        "--no-prompt-templates", "--no-themes", "--no-context-files",
        "--provider", "gateway", "--model", model,
        "--system-prompt", "你是对话助手。请用用户的语言作答，忽略每条输入开头的消息编号，不要复述编号。",
        env=_configure(folder, model, gateway), cwd=folder,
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


class _Session:
    def __init__(self, process, emit):
        self.process, self.emit = process, emit
        self.requests: dict[str, _Input] = {}
        self.by_text: dict[str, _Input] = {}
        self.owner: _Input | None = None
        self.streamed = False
        self.host_failed = False

    async def submit(self, rid: str, text: str, priority: str | None = None):
        if rid in self.requests:
            return
        command = "prompt" if priority is None else _COMMANDS.get(priority)
        if not command:
            await self.emit(rid, "rejected", {})
            return
        # Pi echoes the user content, not the RPC command ID. A fresh marker
        # disambiguates identical prompts and keeps ! and / out of command position.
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
        if not item or item.done or item.echoed or self.owner is not None:
            raise RuntimeError("Ambiguous or foreign Pi echo")
        await self.accepted(item)
        self.owner = item
        item.echoed = True
        self.streamed = False
        await self.emit(item.rid, "echo", {})

    async def finish_message(self, message):
        if not self.owner:
            raise RuntimeError("Missing echoed prompt")
        item = self.owner
        failed = message.get("stopReason") != "stop"
        # A later guide can succeed after a failed host, or fail independently.
        # Its result must not replace the outcome of the original input.
        if item.priority is None:
            self.host_failed = failed
        content = _text(message)
        if content and not self.streamed and not failed:
            await self.emit(item.rid, "delta", {"text": content})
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
        await self.emit(item.rid, "result", result)
        item.done = True
        self.owner = None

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
        elif kind == "message_update":
            change = record["assistantMessageEvent"]
            if change["type"] == "text_delta" and change.get("delta"):
                if not self.owner:
                    raise RuntimeError("No owner for delta")
                self.streamed = True
                await self.emit(self.owner.rid, "delta", {"text": change["delta"]})
        elif kind == "agent_settled":
            if record.get("aborted") or self.host_failed or any(not v.done for v in self.requests.values()):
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
    def __init__(self, model: str, gateway: Gateway | None = None):
        self.model = model
        self.gateway = gateway

    async def run(self, run_id: str, text: str, history: list[dict],
                  control: asyncio.Queue, emit: Callable) -> None:
        try:
            with tempfile.TemporaryDirectory(prefix="interactive-pi-") as folder:
                process = await _launch(Path(folder), self.model, self.gateway)
                session = _Session(process, emit)
                try:
                    await session.submit(run_id, _history_prompt(text, history))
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
