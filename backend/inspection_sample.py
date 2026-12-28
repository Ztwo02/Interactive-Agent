"""Read bounded operator observations without granting API pods access to the broker."""
import json
import math
import time
from pathlib import Path

from .store import iso

MAX_BYTES = 640 * 1024


def number(obj, key, low=0):
    n = obj[key]
    if type(n) is not int or n < low or n >= 2**63:
        raise ValueError("Invalid numeric field")
    return n


def read_sample(cfg, project, sid, data, view):
    path = Path(cfg.inspection_file)
    try:
        with path.open("rb") as stream:
            buf = stream.read(MAX_BYTES + 1)
    except FileNotFoundError:
        return None
    if len(buf) > MAX_BYTES:
        raise ValueError("Observation too large")
    doc = json.loads(buf)
    if (doc.get("version") != 1 or doc.get("workspace") != cfg.workspace or
            doc.get("project") != project or doc.get("session_id") != sid):
        return None
    raw = doc.get(view)
    if not raw:
        return None
    ts = float(raw["sampled_at"])
    if not math.isfinite(ts) or not 0 < ts <= time.time()+10:
        raise ValueError("Invalid sample time")
    if view == "redis":
        prefix = f"ia:{cfg.workspace}:"
        pending = prefix+"pending"
        allowed = {pending}
        allowed.update(prefix+project+":inbox:"+v["worker_id"] for v in data["runs"] if v["worker_id"])
        rows = [dict(key=x["key"], length=number(x,"length"), ttl=number(x,"ttl",-2),
                     pending=x["key"] == pending) for x in raw["keys"][:16] if x["key"] in allowed]
        return dict(captured_at=iso(ts), keys=rows)
    if view != "kafka" or raw.get("topic") != cfg.topic:
        return None
    # Tie every public field to SQL or to a typed transport coordinate. Never pass through bodies.
    known = {e["seq"]: e for e in data["events"]}
    partitions = {}
    if not 1 <= len(raw["partitions"]) <= 64:
        raise ValueError("Invalid partition set")
    for p in raw["partitions"]:
        part = number(p,"partition")
        begin, start, end = (number(p,k) for k in ("beginning","start","end"))
        if part in partitions or not begin <= start <= end:
            raise ValueError("Invalid broker coordinates")
        partitions[part] = dict(partition=part,beginning=begin,start=start,end=end,complete=p["complete"] is True)
    messages = []
    for m in raw["messages"][:4096]:
        seq, part, off = (number(m,k) for k in ("seq","partition","offset"))
        e = known.get(seq)
        if e is None or part not in partitions:
            continue
        if not partitions[part]["start"] <= off < partitions[part]["end"]:
            continue
        if any(m.get(k) != e[k] for k in ("run_id","host_run_id","kind")):
            continue
        messages.append(dict(seq=seq, run_id=e["run_id"], host_run_id=e["host_run_id"],
                             kind=e["kind"], partition=part, offset=off, timestamp_ms=number(m,"timestamp_ms"),
                             key_scope="session", key_matches=m["key_scope"]=="session" and m["key_matches"] is True))
    return dict(captured_at=iso(ts), topic=cfg.topic, partitions=list(partitions.values()),
                messages=sorted(messages, key=lambda m:m["seq"], reverse=True))
