"""Signed-off profiles are part of the release. Deployment may only narrow their scope."""
from __future__ import annotations

import asyncio
from hashlib import sha256
import json
import os
from pathlib import Path
import re
from typing import Literal

from pydantic import Field

from .toolbox import Args, ToolError
from .window_tool import NAME, WindowConfig, WindowQuery, query

SKILL = "triage-restarts"
APPROVED = "7d3eb1e4a08e0e933f85493a91d42d83874be914bc96f8c0317c63b4f1078283"
FOLDER = Path(__file__).with_name("skills")
READS = frozenset({"knowledge_search", "knowledge_open", "ops_inspect"})


class Profile(Args):
    project: str = Field(pattern=r"^[a-z][a-z0-9-]{0,47}$")
    skills: list[Literal["triage-restarts"]] = Field(default_factory=list, max_length=1)
    maintenance: WindowConfig | None = None


def profile(project):
    path = os.getenv("IA_CAPABILITIES_FILE")
    if not path:
        return None
    try:
        rows = [Profile.model_validate(row) for row in json.loads(Path(path).read_bytes())]
        if len({v.project for v in rows}) != len(rows):
            raise ValueError()
        return next((v for v in rows if v.project == project), None)
    except (OSError, TypeError, ValueError):
        raise ToolError("项目工具清单无效，请联系管理员。") from None


def reviewed_text():
    folder = FOLDER / SKILL
    file = folder / "SKILL.md"
    try:
        if (folder.is_symlink() or file.is_symlink() or not file.is_file()
                or file.stat().st_size > 4096 or set(folder.iterdir()) != {file}):
            raise ValueError()
        raw = file.read_bytes()
        if sha256(raw).hexdigest() != APPROVED:
            raise ValueError()
        return raw.decode().split("---\n", 2)[2]
    except (OSError, ValueError, IndexError):
        raise ToolError("排障说明与审核版本不一致，已停用。") from None


def install(box, store, job, targets, lookup):
    initial = profile(job.project)
    if not initial:
        return
    window = initial.maintenance
    if SKILL in initial.skills and READS <= set(box.tools):
        text = reviewed_text()

        def guide(rid, question):
            if (not re.search(r"重启原因|重启排查|频繁重启|反复重启|排查.{0,12}重启|为什么.{0,12}重启", question)
                    or rid in box.proof.clarify):
                return ""
            tid = box.proof.selected.get(rid)
            if not tid:
                box.proof.clarify[rid] = [t.id for t in targets]
                return "缺少排障目标，请先询问服务编号。"
            box.restrictions[rid] = READS
            box.skills[rid] = SKILL
            box.proof.needs[rid].update({"ops_inspect", "knowledge_search"})
            return ("按已审核的只读排障步骤处理。\n" + text +
                    f"\n先用关键词「重启排查」查手册，然后用 target={tid} 查现场。")

        box.guide = guide
    if not window or not set(window.targets).intersection(t.id for t in targets):
        return
    registered = {t.id: t for t in targets if t.id in window.targets}
    box.proof.windows = set(registered)

    async def lookup_window(rid, args):
        if args.target not in registered or box.proof.window_id.get(rid) != args.target:
            raise ToolError("请先明确指定唯一测试目标并询问其维护窗口。")

        async def check():
            if (await asyncio.to_thread(profile, job.project) != initial
                    or registered[args.target] not in await lookup(rid)):
                raise ToolError("维护窗口工具的权限或配置已变化。")

        result = await query(window, args.target, check)
        return result

    box.add(NAME, "仅在用户询问维护窗口时查询单个测试服务。只读结果不代表审批授权。可用编号：" +
            "、".join(registered), WindowQuery, lookup_window, timeout=8)
