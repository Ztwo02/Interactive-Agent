"""Conversation helpers and the offline stream. Only Pi talks to a model."""
from __future__ import annotations

import asyncio
import json
import os
from collections import deque

from .demo import sample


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


async def run_demo(host, text, history, control, emit):
    seconds = min(120, max(0, float(os.getenv("IA_DEMO_SECONDS", "7"))))
    waiting = deque([(host, text)])
    prompts = [m["content"] for m in history if m["role"] == "user"]
    seen = {host}
    await emit(host, "ready", {})
    while waiting:
        rid, text = waiting.popleft()
        await emit(rid, "echo", {})
        reply = sample(text, prompts)
        prompts.append(text)
        interrupted = False
        # Keep long code examples within one event page and avoid a SQL write per character.
        width = max(4, (len(reply) + 71) // 72)
        chunks = [reply[i:i + width] for i in range(0, len(reply), width)]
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
            entry = (guide, item["text"])
            if level == "now":
                waiting.appendleft(entry)
                interrupted = True
                break
            waiting.append(entry)
        await emit(rid, "result", {
            "subtype": "error_during_execution" if interrupted else "success",
            "is_error": interrupted, "input_tokens": None, "output_tokens": None,
            **({"interrupted_by": guide} if interrupted else {}),
        })
