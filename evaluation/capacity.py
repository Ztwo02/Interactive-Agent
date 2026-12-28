"""One explicit, bounded measurement on a disposable private project. Never retry an input."""
from __future__ import annotations

import argparse
import asyncio
from collections import Counter
from contextlib import suppress
from dataclasses import dataclass
from getpass import getpass
import json
from pathlib import Path
import re
from time import monotonic
from urllib.parse import urlsplit
from uuid import uuid4

import aiohttp

from backend.diagnostics import distribution
from backend.private_net import internal_client, private_url


CASES = {
    "chat": ("只回复两个字：收到。", None),
    "manual": ("只查项目手册，订单服务允许几个副本？用一句话回答。", "knowledge_search"),
    "inspect": ("请只查询 order-test 当前就绪数。用一句话回答。", "ops_inspect"),
}
FINAL = {"done", "failed", "unknown", "cancelled"}


class StopTrial(Exception):
    """Uncertain delivery or a broken invariant stops creation of new sessions."""


@dataclass(frozen=True)
class Measurement:
    status: str
    elapsed_ms: float
    first_ms: float | None
    tools_ms: list[int]
    inputs: int
    outputs: int
    unknown: int


def summary(rows, seconds):
    counts = Counter(x.status for x in rows)
    return dict(samples=len(rows), outcomes=dict(counts),
                error_rate=round(1-counts["done"]/len(rows), 5) if rows else None,
                successful_per_second=round(counts["done"]/seconds, 4) if seconds else None,
                elapsed_seconds=round(seconds, 3),
                turnaround=distribution(x.elapsed_ms for x in rows),
                first_delta=distribution(x.first_ms for x in rows if x.first_ms is not None),
                tools=distribution(ms for x in rows for ms in x.tools_ms),
                input_tokens=sum(x.inputs for x in rows), output_tokens=sum(x.outputs for x in rows),
                unconfirmed_attempts=sum(x.unknown for x in rows))


class Trial:
    def __init__(self, client, base, project):
        self.client = client
        self.root = base + "/api/v2"
        self.path = "/projects/" + project
        self.headers = {"Origin": base}
        self.cookies = {}
        self.seen = set()

    def connect(self, path, data=None, **headers):
        return self.client.request("POST" if data is not None else "GET", self.root + path,
                                   json=data, headers={**self.headers, **headers},
                                   cookies=self.cookies, allow_redirects=False)

    async def json(self, path, data=None, **headers):
        async with self.connect(path, data, **headers) as r:
            if r.status == 204:
                return None
            if r.status not in (200, 201, 202):
                raise StopTrial("http_" + str(r.status))
            if path == "/auth/login":
                self.cookies = {k: v.value for k, v in r.cookies.items()}
            return await r.json()

    async def login(self, name, password):
        data = await self.json("/auth/login", {"login": name, "password": password})
        self.headers["X-IA-CSRF"] = data["csrf"]

    async def one(self, case):
        prompt, expected = CASES[case]
        sid = (await self.json(self.path + "/sessions", {"title": "验收 · " + case}))["id"]
        path = self.path + "/sessions/" + sid
        started = monotonic()
        run = await self.json(path + "/messages", {"text": prompt},
                              **{"Idempotency-Key": uuid4().hex})
        rid = run["run_id"]
        if rid in self.seen or run["session_id"] != sid:
            raise StopTrial("duplicate_or_wrong_owner")
        self.seen.add(rid)
        first = None
        cursor = 0
        terminal = None
        async with self.connect(path + "/stream") as r:
            if r.status != 200:
                raise StopTrial("stream_unavailable")
            async for line in r.content:
                if not line.startswith(b"data:"):
                    continue
                e = json.loads(line[5:])
                if (e["session_id"] != sid or e["run_id"] != rid or e["host_run_id"] != rid
                        or e["id"] != cursor+1):
                    raise StopTrial("event_mismatch")
                cursor = e["id"]
                if e["kind"] == "delta" and first is None:
                    first = (monotonic()-started)*1000
                if e["kind"] in FINAL:
                    terminal = e["kind"]
                    break
        elapsed = (monotonic()-started)*1000
        if terminal in (None, "unknown"):
            raise StopTrial("unconfirmed_run")
        snapshot = await self.json(path)
        runs = snapshot["runs"]
        if len(runs) != 1 or runs[0]["id"] != rid or runs[0]["status"] != terminal:
            raise StopTrial("snapshot_mismatch")
        result = runs[0]
        tools = result.get("tools", [])
        attempts = result.get("attempts", [])
        if any(a["run_id"] != rid or a["host_run_id"] != rid for a in attempts):
            raise StopTrial("usage_mismatch")
        if terminal == "done":
            names = {x["name"] for x in tools if x["status"] == "ok"}
            if first is None or not result["answer"] or not attempts:
                terminal = "missing_output_or_usage"
            elif (expected and expected not in names) or (not expected and tools):
                terminal = "unexpected_tools"
        return Measurement(terminal, elapsed, first,
                           [x["duration_ms"] for x in tools if x.get("duration_ms") is not None],
                           result["input_tokens"] or 0, result["output_tokens"] or 0,
                           sum(a["metering"] != "confirmed" for a in attempts))


async def measure(trial, case, requests, sessions, memory_file=None):
    rows, faults, samples = [], [], []
    work = iter(range(requests))
    finished = asyncio.Event()

    async def sample():
        d = await trial.json(trial.path + "/diagnostics")
        data = {key: d[key]["count"] for key in ("pending", "queued", "outbox")}
        if memory_file:
            data["memory_bytes"] = int(memory_file.read_text().strip())
        samples.append(data)

    async def monitor():
        try:
            while not finished.is_set():
                with suppress(TimeoutError):
                    await asyncio.wait_for(finished.wait(), 1)
                await sample()
        except (OSError, KeyError, ValueError, StopTrial, aiohttp.ClientError):
            faults.append("monitor_failed")

    async def slot():
        while not faults and next(work, None) is not None:
            try:
                row = await trial.one(case)
                rows.append(row)
                if row.unknown:
                    faults.append("unconfirmed_usage")
            except StopTrial as exc:
                faults.append(str(exc))
            except (aiohttp.ClientError, OSError, KeyError, ValueError, TypeError):
                faults.append("delivery_or_schema_unknown")

    await sample()
    start = monotonic()
    observer = asyncio.create_task(monitor())
    try:
        await asyncio.gather(*(slot() for _ in range(sessions)))
    finally:
        elapsed = monotonic()-start
        finished.set()
        await observer
    return {**summary(rows, elapsed), "case": case, "concurrency": sessions, "requested": requests,
            "complete": len(rows) == requests and not faults, "stopped_for": sorted(set(faults)),
            "diagnostic_samples": len(samples),
            "observed_peak": {k: max(d[k] for d in samples) for k in samples[0]}}


def options(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--origin", required=True, help="Loopback HTTP or a private HTTPS origin")
    p.add_argument("--ca")
    p.add_argument("--project", required=True)
    p.add_argument("--login", required=True)
    p.add_argument("--case", required=True, choices=CASES)
    p.add_argument("--sessions", required=True, type=int, choices=(1, 2, 4, 8))
    p.add_argument("--requests", required=True, type=int)
    p.add_argument("--memory-current", type=Path, help="Optional cgroup v2 memory.current on the test host")
    p.add_argument("--allow-load", action="store_true", required=True,
                   help="Create a warmup and new chats on a disposable test instance. Consumes inference quota.")
    a = p.parse_args(argv)
    try:
        a.origin = private_url(a.origin)
    except ValueError as exc:
        p.error(str(exc))
    if urlsplit(a.origin).path or not re.fullmatch(r"[a-z][a-z0-9-]{0,47}", a.project):
        p.error("Use an origin without a path and a valid project ID")
    if not a.sessions <= a.requests <= 100:
        p.error("Requests must be at least the concurrency and at most 100 per invocation")
    if a.memory_current and (a.memory_current.name != "memory.current" or not a.memory_current.is_file()):
        p.error("Expected a cgroup v2 memory.current file")
    return a


async def main(a):
    password = getpass("专用验收账号密码（本次将执行预热并消耗推理额度） ")
    async with internal_client(a.origin, ca=a.ca, timeout=360) as client:
        trial = Trial(client, a.origin, a.project)
        await trial.login(a.login, password)
        try:
            meta = await trial.json("/projects")
            p = next((x for x in meta["items"] if x["id"] == a.project), None)
            if not p or not {"admin", "member"} <= set(p["roles"]):
                raise StopTrial("need_trial_project_admin_and_member")
            if a.case == "inspect" and "order-test" not in p["targets"]:
                raise StopTrial("missing_order_test")
            if a.case == "manual" and not p["examples"]:
                raise StopTrial("missing_sample_manual")
            if a.memory_current:
                int(a.memory_current.read_text().strip())
            await trial.json(trial.path + "/diagnostics")
            warmup = await trial.one(a.case)
            if warmup.status != "done" or warmup.unknown:
                raise StopTrial("check_warmup")
            report = await measure(trial, a.case, a.requests, a.sessions, a.memory_current)
            print(json.dumps(report, ensure_ascii=False))
            return 0 if report["complete"] and not report["error_rate"] else 1
        finally:
            with suppress(aiohttp.ClientError, StopTrial, OSError):
                await trial.json("/auth/logout", {})


if __name__ == "__main__":
    try:
        raise SystemExit(asyncio.run(main(options())))
    except StopTrial as err:
        raise SystemExit("验收已停止，核对在途任务后再继续。原因 " + str(err)) from None
    except (aiohttp.ClientError, ValueError, OSError, KeyError, TypeError):
        raise SystemExit("验收停止。请核对内网配置、服务状态和在途任务。") from None
