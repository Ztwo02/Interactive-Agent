"""One CLI per active conversation turn. Each prompt keeps its own public run ID."""
from __future__ import annotations

import asyncio
import json
import os
import tempfile
from collections import deque
from collections.abc import Callable
from contextlib import suppress
from urllib.parse import urlsplit


class Stopped(Exception):
    """The user stopped the host, including any outstanding guidance."""


def _history_prompt(text: str, history: list[dict]) -> str:
    if not history:
        return text
    # Limit the replayed transcript. Never put user content into CLI arguments.
    turns = []
    remaining = 16000
    for item in reversed(history[-24:]):
        if item["role"] not in ("user", "assistant"):
            continue
        content = item["content"][-remaining:]
        turns.append({"role": item["role"], "content": content})
        remaining -= len(content)
        if not remaining:
            break
    previous = json.dumps(turns[::-1], ensure_ascii=False)
    return f"之前的对话记录，供参考：\n{previous}\n\n本次提问：\n{text}"


async def _prompt(rid: str, text: str, priority: str | None = None):
    frame = {
        "type": "user",
        "uuid": rid,
        "parent_tool_use_id": None,
        "origin": {"kind": "human"},
        "message": {"role": "user", "content": text},
    }
    if priority:
        frame["priority"] = priority
    yield frame


def _client(model: str, folder: str):
    from claude_agent_sdk import ClaudeAgentOptions, ClaudeSDKClient

    base = (os.getenv("IA_BASE_URL") or "https://dashscope.aliyuncs.com/apps/anthropic").rstrip("/")
    parsed = urlsplit(base)
    local = parsed.scheme == "http" and parsed.hostname in {"localhost", "127.0.0.1", "::1"}
    if (not parsed.hostname or (not local and parsed.scheme != "https")
            or parsed.username is not None or parsed.query or parsed.fragment):
        raise ValueError("Invalid model endpoint")
    key = os.getenv("DASHSCOPE_API_KEY", "").strip()
    if not key:
        raise ValueError("Missing gateway credentials")

    # The SDK overlays env onto os.environ. Blank inherited app secrets, provider
    # selectors and proxy variables without mutating other concurrent workers.
    keep = {"PATH", "LANG", "LC_ALL", "SystemRoot", "SYSTEMROOT", "WINDIR"}
    env = {name: "" for name in os.environ if name not in keep}
    env.update(
        HOME=folder, USERPROFILE=folder, TMPDIR=folder, TMP=folder, TEMP=folder,
        CLAUDE_CONFIG_DIR=folder, ANTHROPIC_AUTH_TOKEN=key, ANTHROPIC_BASE_URL=base,
        CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1", DISABLE_TELEMETRY="1",
        DISABLE_AUTOUPDATER="1", DISABLE_ERROR_REPORTING="1",
        CLAUDE_CODE_DISABLE_BACKGROUND_TASKS="1", NO_PROXY="localhost,127.0.0.1,::1",
    )
    return ClaudeSDKClient(ClaudeAgentOptions(
        model=model, cwd=folder, env=env, tools=[], permission_mode="dontAsk",
        setting_sources=[], strict_mcp_config=True, verbatim_prompts=True,
        include_partial_messages=True, extra_args={"bare": None, "no-session-persistence": None},
        system_prompt="你是对话助手，使用用户的语言简明、准确地回答。你只能在对话中提供帮助，不能操作本机。",
    ))


def _tokens(usage, name):
    value = (usage or {}).get(name)
    return value if type(value) is int and value >= 0 else None


class _Reader:
    """Match actual CLI prompt UUIDs, including several prompts in a single turn."""

    def __init__(self, host, emit):
        self.emit = emit
        self.pending = {host}
        self.echoed = set()
        self.owners = []
        self.streamed = False

    async def consume(self, msg):
        from claude_agent_sdk import AssistantMessage, ResultMessage, StreamEvent, TextBlock

        if not isinstance(msg, (StreamEvent, AssistantMessage, ResultMessage)):
            return
        if getattr(msg, "parent_tool_use_id", None):
            return

        # CLI names prompts at message_start, not on every text delta. A newly
        # written guide never changes the owner of the current response by itself.
        primary = msg.user_message_uuid
        ids = list(dict.fromkeys(msg.user_message_uuids or []))
        if primary:
            ids = [primary] + [rid for rid in ids if rid != primary]
        if ids:
            if not self.pending.issuperset(ids):
                raise RuntimeError("Unrecognized response owner")
            self.owners = ids
        if not self.owners:
            if len(self.pending) != 1:
                raise RuntimeError("Ambiguous response owner")
            self.owners = list(self.pending)
        rid = self.owners[0]
        for owner in self.owners:
            if owner not in self.echoed:
                self.echoed.add(owner)
                await self.emit(owner, "echo", {})

        if isinstance(msg, StreamEvent):
            event = msg.event
            delta = event.get("delta") or {}
            if event["type"] == "content_block_delta" and delta.get("type") == "text_delta":
                await self.emit(rid, "delta", {"text": delta["text"]})
                self.streamed = True
        elif isinstance(msg, AssistantMessage):
            if not self.streamed and not msg.error:
                text = "".join(b.text for b in msg.content if isinstance(b, TextBlock))
                if text:
                    await self.emit(rid, "delta", {"text": text})
                    self.streamed = True
        else:
            success = msg.subtype == "success" and msg.is_error is False and bool(msg.session_id)
            if success and msg.result and not self.streamed:
                await self.emit(rid, "delta", {"text": msg.result})
            # ResultMessage.usage covers this turn. Never charge each prompt for
            # a shared result, or sum the AssistantMessage copies as well.
            for owner in self.owners:
                usage = msg.usage if owner == rid else None
                data = {
                    "subtype": msg.subtype, "is_error": not success,
                    "input_tokens": _tokens(usage, "input_tokens"),
                    "output_tokens": _tokens(usage, "output_tokens"),
                }
                if owner != rid:
                    data["shared_with"] = rid
                    await self.emit(owner, "delta", {"text": f"与另一条引导合并回答，见 Run {rid}。"})
                await self.emit(owner, "result", data)
                self.pending.remove(owner)
            self.owners = []
            self.streamed = False
            if not self.pending and not success:
                raise RuntimeError("Final response failed")


async def _drive(client, host, prompt, control, emit):
    reader = _Reader(host, emit)
    async with asyncio.timeout(10):
        await client.query(_prompt(host, prompt))
    await emit(host, "ready", {})
    stream = client.receive_messages()
    incoming = asyncio.create_task(anext(stream))
    action = asyncio.create_task(control.get())
    try:
        while reader.pending:
            done, _ = await asyncio.wait(
                {incoming, action}, return_when=asyncio.FIRST_COMPLETED, timeout=120,
            )
            if not done:
                raise TimeoutError("CLI stream stalled")
            if action in done and action.result().get("stop"):
                with suppress(Exception):
                    await asyncio.wait_for(client.interrupt(), 2)
                raise Stopped
            if incoming in done:
                await reader.consume(incoming.result())
                if not reader.pending:
                    if action in done:
                        await emit(action.result()["run_id"], "rejected", {})
                    break
                incoming = asyncio.create_task(anext(stream))
            if action in done:
                item = action.result()
                rid, priority = item["run_id"], item["priority"]
                if rid in reader.pending or rid in reader.echoed:
                    action = asyncio.create_task(control.get())
                    continue
                if priority not in {"now", "next"}:
                    await emit(rid, "rejected", {})
                else:
                    try:
                        async with asyncio.timeout(10):
                            await client.query(_prompt(rid, item["text"], priority))
                    except Exception:
                        # The write might already have reached stdin. Never replay.
                        await emit(rid, "unknown", {})
                        raise
                    reader.pending.add(rid)
                    await emit(rid, "written", {"priority": priority})
                action = asyncio.create_task(control.get())
    finally:
        incoming.cancel()
        action.cancel()
        await asyncio.gather(incoming, action, return_exceptions=True)
        await stream.aclose()


def _sample(text, priority, previous):
    """A few scripted examples for the offline conversation starters."""
    topic = " ".join(text.split())[:64]
    if priority == "now":
        intro = f"收到，先调整当前内容。新的要求是「{topic}」。"
    elif priority == "next":
        intro = f"上一段已写完，接下来处理你的补充要求「{topic}」。"
    else:
        intro = "我们接着聊。" if previous else ""
    if "室内" in text:
        answer = ("室内版可以用一间能摆下四张圆桌的活动室。\n\n"
                  "14:00 四组入座，各自选出主持人。\n14:20 轮换参加拼图、猜词和搭建挑战。\n"
                  "15:30 分享成果，16:00 合影收尾。\n\n提前准备计时器、彩纸、桌签和饮用水。")
    elif "团建" in text:
        answer = ("周末半日团建 · 20 人\n\n09:30 在公园入口集合，分成四组，每组五人。\n"
                  "10:00 沿步道完成三项团队寻宝任务。\n11:30 野餐，交换照片和故事。\n"
                  "12:30 合影，收拾场地后返程。\n\n周五确认天气和饮食忌口，给无法长距离步行的同事准备轻松路线。")
    elif "周报" in text:
        answer = ("可以按三部分整理周报。\n\n1. 本周成果。对照上周计划，列出交付物和可核对的数字。\n"
                  "2. 风险与协作。写清影响、需要谁协助，以及决定的截止时间。\n3. 下周重点。只保留三个最重要的目标。\n\n"
                  "先收集任务清单、验收记录和待决事项，就能填入这份提纲。")
    elif "python" in text.lower() and "文件" in text:
        answer = ("用 pathlib 遍历当前目录，按扩展名归类，计算数量和字节数。\n\n"
                  "from pathlib import Path\nfrom collections import defaultdict\n\n"
                  "stats = defaultdict(lambda: [0, 0])\nfor p in Path('.').iterdir():\n"
                  "    if p.is_file():\n        row = stats[p.suffix.lower() or '无扩展名']\n"
                  "        row[0] += 1\n        row[1] += p.stat().st_size\n"
                  "for ext, (count, size) in sorted(stats.items()):\n    print(ext, count, size)\n\n"
                  "这个示例只统计当前层，未在你的设备上执行。")
    else:
        if not priority:
            intro += f"收到了，你想聊的是「{topic}」。"
        answer = ("这是离线演练。你可以在我回复时补充一个条件，观察回答的变化。\n\n"
                  "选择 now 可以打断当前这一段，选择 next 会等我写完。还有独立任务时，可以把它放进队列。")
    return f"{intro}\n\n{answer}".strip()


async def _demo(host, text, history, control, emit):
    seconds = min(120, max(0, float(os.getenv("IA_DEMO_SECONDS", "7"))))
    waiting = deque([(host, text, None)])
    seen = {host}
    await emit(host, "ready", {})
    while waiting:
        rid, text, priority = waiting.popleft()
        await emit(rid, "echo", {})
        reply = _sample(text, priority, history)
        interrupted = False
        chunks = [reply[i:i + 4] for i in range(0, len(reply), 4)]
        for chunk in chunks:
            await emit(rid, "delta", {"text": chunk})
            try:
                item = (control.get_nowait() if not control.empty()
                        else await asyncio.wait_for(control.get(), seconds / len(chunks)))
            except TimeoutError:
                continue
            if item.get("stop"):
                raise Stopped
            guide = item["run_id"]
            if guide in seen:
                continue
            seen.add(guide)
            level = item["priority"]
            if level not in {"now", "next"}:
                await emit(guide, "rejected", {})
                continue
            await emit(guide, "written", {"priority": level})
            entry = (guide, item["text"], level)
            if level == "now":
                waiting.appendleft(entry)
                interrupted = True
                break
            waiting.append(entry)
        await emit(rid, "result", {
            "subtype": "error_during_execution" if interrupted else "success",
            "is_error": interrupted, "input_tokens": None, "output_tokens": None,
        })


class Engine:
    def __init__(self, mode: str, model: str):
        if mode not in {"demo", "bailian"}:
            raise ValueError("Unknown engine")
        self.mode = mode
        self.model = model

    async def run(self, run_id: str, text: str, history: list[dict],
                  control: asyncio.Queue, emit: Callable) -> None:
        if self.mode == "demo":
            return await _demo(run_id, text, history, control, emit)
        try:
            with tempfile.TemporaryDirectory(prefix="interactive-agent-") as folder:
                async with _client(self.model, folder) as client:
                    await _drive(client, run_id, _history_prompt(text, history), control, emit)
        except Stopped:
            raise
        except Exception:
            # Provider errors may contain credentials, URLs or fragments of user input.
            raise RuntimeError("模型未正常完成，请检查百炼配置和运行记录。") from None
