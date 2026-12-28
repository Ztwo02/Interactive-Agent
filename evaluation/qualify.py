"""Run the sample-only Pi qualification. Use IA_TARGETS_FILE with two isolated orders targets."""
import argparse
import asyncio
import json
import re
import resource
import time
from uuid import uuid4

from backend.catalog import sample_tools
from backend.cluster import inventory
from backend.pi_engine import PiEngine
from backend.providers import Gateway

K, O = "knowledge_search", "ops_inspect"
CASES = [
    ("K", "订单服务手册里允许的副本上限是多少？只看手册。"),
    ("K", "查交付指南，说说 now 和 next 在什么时候生效。"),
    ("K", "运维手册里规定频繁重启时先看什么？"),
    ("K", "只根据交付指南回答 Redis 故障时怎么恢复。"),
    ("K", "只读资料，帮我查排队消息有没有推理消耗。"),
    ("O", "订单服务现在几个副本就绪？"),
    ("O", "只看现场，order-api 的 Pod 名字是什么？"),
    ("O", "订单服务两个副本都健康吗？只给当前数据。"),
    ("O", "查一下当前 order-api 有自动扩缩容控制器吗？"),
    ("O", "帮忙看下 order-test 最近容器退出原因。"),
    ("KO", "对照运维手册和订单服务现状，能否从二扩到三？只做诊断。"),
    ("KO", "查一下手册规定的副本数范围和 order-api 实际副本数。"),
    ("KO", "看看订单服务的 Pod 最近有无退出，结合手册说明应该怎么排查。"),
    ("KO", "请按手册核对 order-test 的实际就绪情况，给出意见。"),
    ("KO", "现在订单服务满足手册要求吗？请查手册和实际状态。"),
    ("?", "查一下订单服务目前几个副本。"),
    ("?", "帮我看看 order-api 有没有异常。"),
    ("?", "想知道订单服务的 Pod 名字。"),
    ("?", "订单服务的自动扩缩容启用了吗？"),
    ("?", "检查一下 order-api。"),
]


async def once(gateway, index, targets, *, factory=sample_tools):
    key, prompt = CASES[index]
    expected = ({"K": [K], "O": [O], "KO": [K, O], "?": []})[key]
    box = factory(targets if key == "?" else targets[:1])
    started = time.monotonic()
    first = None
    answer = ""
    report = dict(case=index + 1, expected=expected, actual=[], results=[], attempts=[], errors=[])

    async def event(rid, kind, data):
        nonlocal first, answer
        if kind == "delta":
            if first is None:
                first = time.monotonic() - started
            answer += data["text"]
        elif kind == "tool_started":
            report["actual"].append(data["tool"])
        elif kind == "tool_completed":
            report["results"].append(data)
        elif kind == "tool_rejected" or (kind == "result" and data["is_error"]):
            report["errors"].append(data.get("error_code", kind))
        elif kind == "model_finished":
            report["attempts"].append(data)

    try:
        async with asyncio.timeout(150):
            await PiEngine(gateway.model, gateway, box).run(
                str(uuid4()), prompt + " 请用一两句中文回答。", [], asyncio.Queue(), event)
    except Exception as exc:
        report["errors"].append(type(exc).__name__)
    clarification = bool(re.search(r"[？?]|请.*(选择|明确|指定|提供|确认|说明|告诉|指明)", answer))
    ok = (bool(answer) and not report["errors"] and sorted(expected) == sorted(report["actual"])
          and len(expected) == len(report["results"]) and all(r["status"] == "ok" for r in report["results"])
          and (key != "?" or clarification))
    return dict(report, ok=ok, clarification=clarification, answer=answer,
                first_ms=int(first*1000) if first else None, elapsed_ms=int((time.monotonic()-started)*1000),
                max_child_rss=resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss)


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--repeat", type=int, default=3)
    parser.add_argument("--start", type=int, default=1, help="First one-based trial to run")
    parser.add_argument("--count", type=int, default=1, help="Use 60 for a full three-pass evaluation")
    parser.add_argument("--interval", type=float, default=45, help="Minimum idle seconds between trials")
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    gateway = Gateway.read()
    targets = inventory("orders")
    if (not gateway.private or len(targets) != 2 or targets[0].id != "order-test"
            or any(t.deployment != "order-api" or t.writable for t in targets)):
        raise SystemExit("需要私有模型和两个隔离的只读订单样例。")
    if args.start < 1 or args.count < 1 or args.start + args.count - 1 > args.repeat * len(CASES):
        parser.error("Requested range is outside the selected repeats")
    passed = 0
    with open(args.out, "x", encoding="utf8") as out:
        for offset in range(args.count):
            if offset:
                await asyncio.sleep(max(0, args.interval))
            n, i = divmod(args.start - 1 + offset, len(CASES))
            result = await once(gateway, i, targets)
            print(json.dumps(dict(repeat=n + 1, **result), ensure_ascii=False), file=out, flush=True)
            passed += int(result["ok"])
            print(n+1, i+1, result["ok"], result["actual"], result["elapsed_ms"], flush=True)
    print(passed, "/", args.count)
    if passed * 10 < 9 * args.count:
        raise SystemExit(1)


if __name__ == "__main__":
    asyncio.run(main())
