"""Validate the opt-in measurement client with generated event streams only."""
from dataclasses import replace
import asyncio
import json
import os

import pytest

from backend.dispatch import Dispatcher
from backend.private_net import internal_client
from backend.store import Store
from evaluation.capacity import Measurement, StopTrial, Trial, measure, options, summary
from platform_helpers import seed, settings
from test_ledger import begin, finish
from test_live_stream import listener


def test_explicit_local_measurement_parameters():
    args = ["--origin","http://127.0.0.1:18143","--project","orders","--case","chat",
            "--sessions","1","--requests","1","--login","test"]
    with pytest.raises(SystemExit):
        options(args)
    args.append("--allow-load")
    assert options(args).requests == 1
    for flag, value in [("--origin","https://example.com"),("--origin","https://test.internal/api"),
                        ("--project","other/orders"),("--requests","101"),("--sessions","4")]:
        with pytest.raises(SystemExit):
            options(args+[flag,value])


def test_measurement_percentiles_and_partial_failures():
    samples = [Measurement("done",110,40,[5,10],400,15,0), Measurement("failed",20,None,[],0,0,1)]
    report = summary(samples, 2)
    assert report["successful_per_second"] == .5 and report["error_rate"] == .5
    assert report["turnaround"] == {"samples":2, "median_ms":65,"p95_ms":110}
    assert report["first_delta"]["samples"] == 1 and report["tools"]["p95_ms"] == 10
    assert report["unconfirmed_attempts"] == 1
    assert summary([], 3)["error_rate"] is None


async def test_uncertainty_halts_admission_and_records_backlog(tmp_path):
    class Stub:
        path = ""
        calls = 0

        async def json(self, path):
            return {k: {"count":self.calls} for k in ("queued","pending","outbox")}

        async def one(self, case):
            self.calls += 1
            if self.calls > 1:
                raise StopTrial("event_mismatch")
            return Measurement("done", 10, 4, [1], 2, 3, 0)

    path = tmp_path / "memory.current"
    path.write_text("4096")
    stub = Stub()
    result = await measure(stub, "manual", 5, 1, path)
    assert not result["complete"] and result["stopped_for"] == ["event_mismatch"]
    assert stub.calls == 2 and result["samples"] == 1
    assert result["observed_peak"]["pending"] == 2 and result["observed_peak"]["memory_bytes"] == 4096


@pytest.mark.skipif(os.getenv("IA_PI_TESTS") != "1", reason="Requires temporary loopback listener")
async def test_measure_one_synthetic_stream_over_local_http(tmp_path):
    cfg = replace(settings(tmp_path), origin="")
    _, password = seed(cfg)
    store = Store(cfg)
    d = Dispatcher(store)

    async def synthetic_chat():
        while not (job := d.claim("trial-pod")):
            await asyncio.sleep(.02)
        ids = begin(d, job, job.rid)
        d.emit(job, job.rid, "delta", {"text":"收到。"})
        finish(d, job, job.rid, ids, 12, 4)
        d.finish(job, "done")

    try:
        async with listener(cfg) as url, internal_client(url, timeout=5) as http:
            client = Trial(http, url, "orders")
            await client.login("owner", password)
            async with asyncio.timeout(6):
                report, _ = await asyncio.gather(measure(client, "chat", 1, 1), synthetic_chat())
            assert report["complete"] and report["outcomes"] == {"done":1}
            assert report["input_tokens"] == 12 and report["output_tokens"] == 4
            assert report["first_delta"]["samples"] == 1
            assert password not in json.dumps(report) and "收到" not in json.dumps(report, ensure_ascii=False)
            await client.json("/auth/logout", {})
    finally:
        store.engine.dispose()
