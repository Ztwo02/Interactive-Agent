"""Export a minimal worker inventory using the operator's own kubectl access.

Pass one or more --cluster alias=/absolute/path/to/kubeconfig options. Mount
only the output directory read-only in the API. No secrets go in the export.
"""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time


def selected_pod(cluster, item):
    meta, spec, status = item["metadata"], item["spec"], item.get("status", {})
    states = status.get("containerStatuses", [])
    return {
        "cluster": cluster,
        "namespace": meta["namespace"],
        "pod": meta["name"],
        "node": spec.get("nodeName", ""),
        "phase": status.get("phase", "Unknown"),
        "started_at": status.get("startTime", ""),
        "ready": any(c.get("type") == "Ready" and c.get("status") == "True"
                     for c in status.get("conditions", [])),
        "restarts": sum(c.get("restartCount", 0) for c in states),
    }


def sample(clusters, namespace, selector):
    rows = []
    for name, config in clusters:
        cmd = ["kubectl", "--kubeconfig", config, "--request-timeout=5s", "-n", namespace,
               "get", "pods", "-l", selector, "-o", "json"]
        out = subprocess.run(cmd, capture_output=True, check=True, timeout=10)
        rows.extend(selected_pod(name, p) for p in json.loads(out.stdout)["items"])
    return {"sampled_at": time.time(), "pods": rows}


def save(dest, data):
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", dir=dest.parent, delete=False) as f:
        json.dump(data, f, ensure_ascii=False)
    try:
        os.chmod(f.name, 0o644)  # A non-root container reads this dedicated directory.
        os.replace(f.name, dest)
    finally:
        Path(f.name).unlink(missing_ok=True)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--cluster", action="append", required=True, metavar="NAME=KUBECONFIG")
    cli.add_argument("--namespace", default="interactive-agent")
    cli.add_argument("--selector", default="app.kubernetes.io/name=interactive-agent,app.kubernetes.io/component=worker")
    cli.add_argument("--out", type=Path, required=True)
    cli.add_argument("--interval", type=int, default=0, help="Seconds between samples, 0 for one export")
    cli.add_argument("--duration", type=int, default=900, help="Maximum runtime in seconds")
    args = cli.parse_args()
    clusters = [s.split("=", 1) for s in args.cluster]
    if not all(len(c) == 2 and c[0] and Path(c[1]).is_file() for c in clusters):
        cli.error("每个集群参数应为 别名=kubeconfig文件路径。")
    deadline = time.monotonic() + args.duration
    while True:
        try:
            data = sample(clusters, args.namespace, args.selector)
            save(args.out, data)
            print(time.strftime("%H:%M:%S"), len(data["pods"]), "Pods", flush=True)
        except (subprocess.SubprocessError, OSError, ValueError, KeyError):
            print("无法读取完整的 Pod 列表，已保留上次采样。", flush=True)
            if not args.interval:
                raise SystemExit(1)
        if args.interval <= 0 or time.monotonic() + args.interval >= deadline:
            break
        time.sleep(max(2, args.interval))


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
