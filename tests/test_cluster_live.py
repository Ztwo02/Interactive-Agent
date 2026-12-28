"""Explicit opt-in test ONLY for the isolated namespace and pinned local trial API."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
import os
import time

import pytest
from sqlalchemy import func, select

from backend.change_models import Attempt, Execution, FollowUp
from backend.cluster_write import resolve_executor, Writer, baseline
from backend.executor import Executor
from change_helpers import BASE, approved, ok, trial
from platform_helpers import disposable

pytestmark = pytest.mark.skipif(
    os.getenv("IA_TRIAL_CLUSTER_CONFIRM")!="ia-trial-order/order-api",
    reason="Mutates only the opt-in Kubernetes trial service")


def test_real_restart_up_down(tmp_path):
    t=resolve_executor("orders","order-test")
    assert (t.namespace,t.deployment)==("ia-trial-order","order-api")
    assert t.api.startswith("https://127.0.0.1:")
    writer=Writer(t)
    first=asyncio.run(writer.observe())
    assert first["ready"]==first["replicas"]==2 and asyncio.run(writer.health())
    report=[]
    with disposable(tmp_path) as cfg, trial(cfg) as lab:
        clients=[Executor(lab.store,name) for name in ("executor-1","executor-2")]
        for desired in [None,3,2]:
            before=asyncio.run(writer.observe())
            assert before["uid"]==first["uid"]
            request=approved(lab,desired,follow=desired==2)
            with ThreadPoolExecutor(2) as pool:
                winners=list(pool.map(lambda worker:worker.claim(),clients))
            assert sum(bool(v) for v in winners)==1
            idx=next(i for i,v in enumerate(winners) if v)
            ticket=winners[idx]
            submitted=time.monotonic()
            asyncio.run(clients[idx].submit(ticket))
            # A repeat delivery of the same opaque ticket cannot issue another mutation.
            asyncio.run(clients[idx].submit(ticket))
            while True:
                state=ok(lab.a.get(BASE+"/"+request["id"]))
                if state["status"]!="observing":
                    break
                assert time.monotonic()-submitted<120
                obs=clients[1-idx].take_observation(now_id=ticket.execution)
                assert obs
                result=asyncio.run(clients[1-idx].observe(obs))
                if result=="observing":
                    time.sleep(1.5)
            assert state["status"]=="verified", (state["status"],state["reason"])
            after=asyncio.run(writer.observe())
            assert after["generation"]==before["generation"]+1
            assert after["ready"]==after["available"]==after["serving"]==(desired or 2)
            assert after["uid"]==before["uid"]
            base_a,base_b=baseline(before),baseline(after)
            if desired:
                assert base_a["template"]==base_b["template"]
            else:
                assert base_b["marker"]==ticket.execution
                assert not ({p["uid"] for p in before["pods"]} & {p["uid"] for p in after["pods"]})
            assert not clients[1-idx].claim()
            row={"operation":request["preview"]["plan"]["op"],"request":request["id"],
                 "approval_steps":len(request["steps"]),"execution":ticket.execution,
                 "generation":[before["generation"],after["generation"]],"ready":[before["ready"],after["ready"]],
                 "pods":[p["name"] for p in after["pods"]],"service":asyncio.run(writer.health()),
                 "elapsed_seconds":round(time.monotonic()-submitted,2)}
            report.append(row)
            print(json.dumps(row))
        with lab.store.tx(False) as db:
            for model,total in [(Execution,3),(Attempt,3),(FollowUp,1)]:
                assert db.scalar(select(func.count()).select_from(model))==total
        task=lab.dispatcher.claim("verify-followup")
        assert task.rid==state["execution"]["follow_up_run_id"]
        assert not lab.dispatcher.claim("duplicate-verifier")
        # This test verifies promotion only. The full stack test exercises generation.
        lab.dispatcher.finish(task,"cancelled")
        assert not lab.dispatcher.claim("duplicate-verifier")
        print("single follow-up",task.rid)
