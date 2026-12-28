"""The only mutating Kubernetes adapter. Load it in the executor, never as a Pi tool."""
from __future__ import annotations

import argparse
import asyncio
from hashlib import sha256
import json
import os
from pathlib import Path
from uuid import UUID, uuid4

from .cluster import Cluster, inventory
from .private_net import internal_client

MARK = "interactive-agent.io/restart"
MARK_PATH = "/spec/template/metadata/annotations/interactive-agent.io~1restart"


class Unsafe(Exception):
    """Refusal established before acceptance. Safe static reason for the operator."""


class Uncertain(Exception):
    """The server may have accepted the action. Only observations are allowed now."""


def resolve_executor(project, target_id):
    path = os.getenv("IA_EXECUTOR_TARGETS_FILE")
    choices = inventory(project, path=path) if path else []
    target = next((item for item in choices if item.id == target_id), None)
    if not target or not target.writable or not target.executor or target.executor == target.reader:
        raise Unsafe("未配置独立的测试执行身份。")
    return target


def fingerprint(spec):
    return sha256(json.dumps(spec, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def baseline(obs):
    template = obs["_deployment"]["spec"]["template"]
    return dict(resource=obs["resource"], uid=obs["uid"], generation=obs["generation"],
                replicas=obs["replicas"], template=fingerprint(template),
                marker=template.get("metadata", {}).get("annotations", {}).get(MARK))


def validate_live(target, obs, action, desired):
    if (not target.writable or target.resource != obs["resource"] or target.environment != "test"
            or not obs["uid"] or not obs["resource_version"]):
        raise Unsafe("仅允许登记的测试服务。")
    dep = obs["_deployment"]
    if dep["metadata"].get("deletionTimestamp") or dep["spec"].get("paused"):
        raise Unsafe("工作负载正在删除或已暂停。")
    if obs.get("autoscaling") is not False:
        raise Unsafe("自动扩缩容已接管或状态未知。")
    if (dep["spec"].get("strategy", {}).get("type") != "RollingUpdate"
            or dep["spec"]["template"]["spec"].get("automountServiceAccountToken") is not False):
        raise Unsafe("只开放已隔离的无状态滚动发布服务。")
    before = obs["replicas"]
    if (not target.minimum <= before <= target.maximum or obs["observed"] != obs["generation"]
            or any(obs[k] != before for k in ("ready", "available", "updated", "serving"))
            or len(obs["pods"]) != before or any(not p["ready"] or p["terminating"] for p in obs["pods"])):
        raise Unsafe("当前发布未稳定，需所有副本及服务端点就绪后再申请。")
    if action == "scale":
        if type(desired) != int or not target.minimum <= desired <= target.maximum:
            raise Unsafe("目标副本数超出允许范围。")
        if desired == before:
            raise Unsafe("当前副本数已经达到目标。")
    elif action != "restart" or desired is not None or not baseline(obs)["marker"]:
        raise Unsafe("不支持的变更，或缺少预留重启标记。")
    if obs.get("quotas") is None:
        raise Unsafe("无法核对资源配额。")
    for quota in obs["quotas"]:
        if not quota["hard"] or not quota["used"]:
            raise Unsafe("资源配额尚未就绪。")
        # The small reference executor only computes pod counts. Fail closed for other quota types.
        for name, amount in quota["hard"].items():
            if name not in ("pods", "count/pods") or name not in quota["used"]:
                raise Unsafe("存在未支持的资源配额，请由管理员核实剩余容量。")
            required = 1 if action=="restart" else max(0, desired-before)
            if int(amount) - int(quota["used"][name]) < required:
                raise Unsafe("剩余 Pod 配额不足。")


def operations(obs, action, desired, execution):
    if str(UUID(execution)) != execution:
        raise Unsafe("执行编号不合法。")
    ops = [dict(op="test", path="/metadata/uid", value=obs["uid"]),
           dict(op="test", path="/metadata/resourceVersion", value=obs["resource_version"])]
    if action == "restart":
        ops.extend([dict(op="test", path=MARK_PATH, value=baseline(obs)["marker"]),
                    dict(op="replace", path=MARK_PATH, value=execution)])
    elif action == "scale":
        ops.extend([dict(op="test", path="/spec/replicas", value=obs["replicas"]),
                    dict(op="replace", path="/spec/replicas", value=desired)])
    else:
        raise Unsafe("未开放此操作。")
    return ops


class Writer:
    def __init__(self, target):
        self.t = target

    async def observe(self):
        return await Cluster(self.t).observe()

    def headers(self):
        return {"Authorization": "Bearer "+Path(self.t.executor).read_text().strip()}

    async def health(self):
        t = self.t
        path = f"/api/v1/namespaces/{t.namespace}/services/http:{t.deployment}:http/proxy/healthz"
        async with internal_client(t.api,ca=t.ca,timeout=5) as client:
            async with client.get(t.api.rstrip("/")+path, headers=self.headers(),
                                  allow_redirects=False) as response:
                if response.status!=200:
                    return False
                body = await response.content.read(128)
                return body.strip() == (t.deployment+" ready").encode()

    async def _patch(self, ops, subresource, execution, *, dry):
        t = self.t
        headers = dict(self.headers(), **{"Content-Type":"application/json-patch+json"})
        params = {"fieldManager":"ia-"+execution, "fieldValidation":"Strict"}
        if dry:
            params["dryRun"]="All"
        async with internal_client(t.api,ca=t.ca,timeout=10) as client:
            async with client.patch(t.api.rstrip("/")+t.path+subresource, params=params,
                    json=ops, headers=headers, allow_redirects=False) as response:
                if response.status in (400,401,403,404,409,422):
                    if dry:
                        detail = (await response.json()).get("message", "")
                        for code in ("IA_TRIAL_TEMPLATE", "IA_TRIAL_MARK", "IA_TRIAL_METADATA", "IA_TRIAL_SCALE"):
                            if code in detail:
                                return dict(refused=code)
                    raise Unsafe(f"集群拒绝变更（HTTP {response.status}），需重新核对目标和权限。")
                if response.status != 200:
                    raise Uncertain("未取得可信回执。")
                result = await response.json()
                return dict(uid=result["metadata"]["uid"], rv=result["metadata"]["resourceVersion"],
                            generation=result["metadata"].get("generation"), replicas=result["spec"]["replicas"],
                            marker=result["spec"].get("template",{}).get("metadata",{}).get("annotations",{}).get(MARK),
                            audit_id=response.headers.get("Audit-Id"))

    async def preflight(self, obs, action, desired, execution):
        validate_live(self.t, obs, action, desired)
        if not await self.health():
            raise Unsafe("服务探测失败，保持只读。")
        # Negative controls are server-side dry runs, never live changes.
        checks = [
            (operations(obs,"restart",None,execution)+[dict(op="replace",
                path="/spec/template/spec/containers/0/image",
                value="example.invalid/negative-control:never-pull")], "", "IA_TRIAL_TEMPLATE"),
            (operations(obs,"restart",None,execution)+[dict(op="add", path="/spec/minReadySeconds",
                value=obs["_deployment"]["spec"].get("minReadySeconds",0)+1)], "", "IA_TRIAL_TEMPLATE"),
            (operations(obs,"restart",None,execution)+[dict(op="add",
                path="/spec/template/metadata/annotations/extra",value="not-allowed")], "", "IA_TRIAL_MARK"),
            (operations(obs,"scale",1,execution),"/scale","IA_TRIAL_SCALE"),
            (operations(obs,"scale",6,execution),"/scale","IA_TRIAL_SCALE"),
        ]
        for ops, suffix, code in checks:
            rejected = await self._patch(ops, suffix, execution, dry=True)
            if rejected.get("refused") != code:
                raise Unsafe("未能验证集群准入限制，保持只读。")
        receipt = await self._patch(operations(obs,action,desired,execution),
                                    "/scale" if action=="scale" else "",execution,dry=True)
        if (receipt.get("uid") != obs["uid"] or (action=="scale" and receipt["replicas"]!=desired)
                or (action=="restart" and receipt["marker"]!=execution)):
            raise Unsafe("服务端预检没有返回预期差异。")

    async def apply(self, obs, action, desired, execution):
        validate_live(self.t, obs, action, desired)
        receipt = await self._patch(operations(obs,action,desired,execution),
                    "/scale" if action=="scale" else "",execution,dry=False)
        if (receipt["uid"] != obs["uid"] or (action=="restart" and receipt["marker"] != execution)
                or (action=="scale" and receipt["replicas"] != desired)):
            raise Uncertain("回执与已批准内容不一致。")
        return receipt


async def audit_target(project, name):
    writer = Writer(resolve_executor(project,name))
    before = await writer.observe()
    print(name, before["ready"], "ready, health", await writer.health())
    desired = before["replicas"]+1 if before["replicas"] < writer.t.maximum else before["replicas"]-1
    for action,value in [("scale",desired), ("restart",None)]:
        await writer.preflight(before,action,value,str(uuid4()))
        print(action,"allowed by server dry run, negative checks blocked")
    after = await writer.observe()
    assert baseline(before)==baseline(after)
    print("baseline unchanged",after["generation"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Only performs dry runs and read-only health checks.")
    parser.add_argument("--project",required=True)
    parser.add_argument("--target",required=True)
    opts=parser.parse_args()
    asyncio.run(audit_target(opts.project,opts.target))
