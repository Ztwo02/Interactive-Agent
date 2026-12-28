"""Test-only Kubernetes inventory. Neither prompts nor the API may provide an endpoint."""
from __future__ import annotations

import asyncio
import json
import os
from datetime import datetime, timezone
from pathlib import Path
import re

from pydantic import Field, model_validator

from .private_net import internal_client, private_url
from .toolbox import Args, ToolError


class Workload(Args):
    id: str = Field(pattern=r"^[a-z][a-z0-9-]{0,47}$")
    project: str = Field(pattern=r"^[a-z][a-z0-9-]{0,47}$")
    cluster: str = Field(pattern=r"^[a-z][a-z0-9-]{0,47}$")
    namespace: str = Field(pattern=r"^[a-z][a-z0-9-]{0,62}$")
    deployment: str = Field(pattern=r"^[a-z][a-z0-9-]{0,62}$")
    environment: str
    aliases: list[str] = Field(default_factory=list, max_length=10)
    api: str
    ca: str
    reader: str
    executor: str | None = None
    writable: bool = False
    minimum: int = Field(default=2, ge=1, le=100)
    maximum: int = Field(default=5, ge=1, le=100)
    owner: str | None = None

    @model_validator(mode="after")
    def check(self):
        private_url(self.api)
        if (not self.api.startswith("https://") or self.environment != "test"
                or not re.search(r"(^|-)(test|trial|sandbox)(-|$)", self.namespace)
                or any(re.search(r"(^|-)(prod|production|live)(-|$)", segment)
                       for segment in (self.namespace, self.cluster, self.deployment))
                or self.minimum > self.maximum or len(set(self.aliases)) != len(self.aliases)
                or not all(0 < len(s) <= 64 for s in self.aliases)):
            raise ValueError("Only explicitly bounded test resources may be registered")
        return self

    @property
    def path(self):
        return f"/apis/apps/v1/namespaces/{self.namespace}/deployments/{self.deployment}"

    @property
    def resource(self):
        return f"{self.cluster}/{self.namespace}/{self.deployment}"


def inventory(project, *, path=None):
    """This allowlist must be supplied as a read-only file by the operator."""
    path = path or os.environ.get("IA_TARGETS_FILE")
    if not path:
        return []
    try:
        entries = [Workload.model_validate(d) for d in json.loads(Path(path).read_bytes())]
        if (len(set(t.resource for t in entries)) != len(entries)
                or len(set((t.project, t.id) for t in entries)) != len(entries)
                or len(set((t.api, t.namespace, t.deployment) for t in entries)) != len(entries)):
            raise ValueError()
        return [t for t in entries if t.project == project]
    except (OSError, ValueError, TypeError):
        raise ToolError("测试服务清单不可用，请联系管理员。") from None


def resolve(targets, name):
    if not targets:
        raise ToolError("该项目未连接测试服务。")
    matches = [t for t in targets if name.casefold() in
               [s.casefold() for s in (t.id, t.deployment, *t.aliases)]]
    if len(matches) > 1:
        raise ToolError("存在多个同名服务，请用户明确目标编号：" + "、".join(t.id for t in matches))
    if len(matches) != 1:
        raise ToolError("无法唯一定位到已授权测试服务，请确认目标编号。")
    return matches[0]


def _owned(row, parents):
    return any(ref.get("controller") and ref.get("uid") in parents
               for ref in row["metadata"].get("ownerReferences", []))


def _pod(row):
    status = row.get("status", {})
    name, uid = row["metadata"]["name"], row["metadata"]["uid"]
    ready = any(c["type"] == "Ready" and c["status"] == "True" for c in status.get("conditions", []))
    containers = status.get("containerStatuses", [])
    exits = []
    for c in containers:
        term = (c.get("lastState", {}).get("terminated") or c.get("state", {}).get("terminated"))
        if term:
            exits.append({k: term[k] for k in ("reason", "exitCode", "finishedAt") if k in term})
    return dict(name=name, uid=uid, ready=ready, terminating=bool(row["metadata"].get("deletionTimestamp")),
                restarts=sum(c.get("restartCount", 0) for c in containers), recent_exits=exits)


class Cluster:
    """Independent read identity. Use owner UIDs, never just name prefixes or labels."""

    def __init__(self, target: Workload):
        self.t = target

    async def observe(self):
        t = self.t
        ns = t.namespace
        headers = {"Authorization": "Bearer " + Path(t.reader).read_text().strip()}
        async with internal_client(t.api, ca=t.ca) as client:
            async def read(path):
                async with client.get(t.api.rstrip("/") + path, headers=headers,
                                      allow_redirects=False) as resp:
                    if resp.status in (401, 403):
                        raise ToolError("集群只读权限不足或已过期。")
                    if resp.status != 200:
                        raise ToolError("未能读取测试服务，请检查集群状态与目标。")
                    result = await resp.json()
                    if result.get("metadata", {}).get("continue"):
                        raise ToolError("集群返回信息不完整，暂停判断。")
                    return result

            dep = await read(t.path)
            if (dep["metadata"].get("labels", {}).get("interactive-agent.io/environment") != "test"
                    or dep["metadata"]["name"] != t.deployment or dep["metadata"]["namespace"] != ns):
                raise ToolError("目标未标识为授权测试服务。")
            requests = (
                f"/apis/apps/v1/namespaces/{ns}/replicasets?limit=250",
                f"/api/v1/namespaces/{ns}/pods?limit=500",
                f"/apis/autoscaling/v2/namespaces/{ns}/horizontalpodautoscalers?limit=250",
                f"/api/v1/namespaces/{ns}/resourcequotas?limit=100",
                f"/api/v1/namespaces/{ns}/events?limit=500",
                f"/apis/discovery.k8s.io/v1/namespaces/{ns}/endpointslices"
                f"?labelSelector=kubernetes.io%2Fservice-name%3D{t.deployment}&limit=100",
            )
            rs, pod_list, hpa, quota, events, slices = await asyncio.gather(*(read(p) for p in requests))
        meta = dep["metadata"]
        children = {row["metadata"]["uid"] for row in rs["items"] if _owned(row, {meta["uid"]})}
        pods = sorted((_pod(row) for row in pod_list["items"] if _owned(row, children)),
                      key=lambda p: p["name"])
        uids = {p["uid"] for p in pods}
        reasons = [{"reason": e["reason"][:80], "time": e.get("lastTimestamp") or e.get("eventTime")}
                   for e in events["items"] if e["involvedObject"].get("uid") in children | uids | {meta["uid"]}]
        managed = any(x["spec"]["scaleTargetRef"].get("kind") == "Deployment"
                      and x["spec"]["scaleTargetRef"].get("name") == t.deployment for x in hpa["items"])
        limits = [dict(hard=q.get("status", {}).get("hard", {}), used=q.get("status", {}).get("used", {}))
                  for q in quota["items"]]
        endpoints = {e.get("targetRef", {}).get("uid") for item in slices["items"]
                     for e in item.get("endpoints", []) if e.get("conditions", {}).get("ready") is True}
        status = dep.get("status", {})
        return dict(target=t.id, resource=t.resource, uid=meta["uid"], generation=meta["generation"],
                    resource_version=meta["resourceVersion"], observed=status.get("observedGeneration"),
                    replicas=dep["spec"].get("replicas", 1), ready=status.get("readyReplicas", 0),
                    available=status.get("availableReplicas", 0), updated=status.get("updatedReplicas", 0),
                    autoscaling=managed, quotas=limits, bounds=[t.minimum, t.maximum], pods=pods,
                    serving=len(uids & endpoints), events=sorted(reasons, key=lambda r: r["time"] or "")[-8:],
                    sampled_at=datetime.now(timezone.utc).isoformat(), _deployment=dep)


def public_observation(value):
    return {k: v for k, v in value.items() if not k.startswith("_") and k != "resource_version"}
