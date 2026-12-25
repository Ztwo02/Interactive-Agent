"""Deterministic, offline examples. No model, files, or user-supplied code are run."""
import re

_WEEK = r"(\d{1,9})人访问[、,，](\d{1,9})人加购[、,，](\d{1,9})人下单"
_SALES = re.compile(r"上周" + _WEEK + r"[。；;，,]?本周" + _WEEK)
_FORMAT = "请保留示例中的两周格式，例如「上周 1000 人访问、200 人加购、80 人下单」。可以替换人数。"


def _shop(text, brief):
    match = _SALES.search("".join(text.split()))
    if not match:
        return _FORMAT
    v0, c0, o0, v1, c1, o1 = map(int, match.groups())
    if not (v0 >= c0 >= o0 and v1 >= c1 >= o1):
        return "请先核对书店人数。每周应满足访问人数 ≥ 加购人数 ≥ 下单人数。"

    def rate(n, d):
        return n / d * 100 if d else None

    def pct(x):
        return "—" if x is None else f"{x:.1f}%"

    metrics = [
        ("加购率", rate(c0, v0), rate(c1, v1)),
        ("加购到下单转化率", rate(o0, c0), rate(o1, c1)),
        ("整体转化率", rate(o0, v0), rate(o1, v1)),
    ]
    rows = ["| 指标 | 上周 | 本周 | 变化 |", "|---|---|---|---|"]
    changes = []
    for name, old, new in metrics:
        change = None if old is None or new is None else round(new - old, 1)
        changes.append(change)
        label = "—" if change is None else ("持平" if change == 0 else f"{change:+.1f} 个百分点")
        rows.append(f"| {name} | {pct(old)} | {pct(new)} | {label} |")
    if None in changes:
        note = "分母为零的指标以「—」显示，请先核对访问和加购记录。"
        action = "有指标缺少分母，先核对访问和加购记录。"
    elif min(changes[:2]) >= 0:
        note = "两个环节的转化率均未下降，建议对比各渠道的访问量。"
        action = "两环节均未下滑，今天按渠道核对流量。"
    elif changes[0] == changes[1]:
        note = "两个环节降幅相同，建议分别检查商品页和支付页。"
        action = "两环节降幅相同，今天检查商品页和支付页。"
    elif changes[0] < changes[1]:
        note = "**加购率**降幅最大，优先排查商品页的库存展示和加购入口。"
        action = "加购率降幅最大，今天排查商品页和库存。"
    else:
        note = "**加购到下单转化率**降幅最大，优先排查支付失败和优惠券使用记录。"
        action = "加购到下单降幅最大，今天排查支付和优惠券。"
    if brief:
        return (f"加购率 {pct(metrics[0][1])}→{pct(metrics[0][2])}，"
                f"加购到下单 {pct(metrics[1][1])}→{pct(metrics[1][2])}。{action}")
    return "\n".join(rows) + "\n\n" + note


def _minutes(text):
    # A deliberately narrow template: never invent a decision, a person or a due date.
    lines = text.splitlines()[1:]
    decided, tasks, open_items = [], [], []
    for line in lines:
        line = line.strip().rstrip("。")
        if not line:
            continue
        if line.startswith("大家同意"):
            decided.append(line.removeprefix("大家同意"))
        elif line.endswith("待确认"):
            open_items.append(line.removesuffix("待确认").rstrip("，"))
        else:
            who, mark, action = line.partition("负责")
            if not mark and not line.startswith("还要"):
                return "离线整理只识别示例中的决定、分工和待确认事项。请按示例逐行填写，或接入模型整理自由文本。"
            action = action if mark else line.removeprefix("还要")
            what, _, due = action.partition("，截至")
            fields = (what, who if mark else "", due)
            tasks.append("| " + " | ".join(v.replace("|", r"\|") for v in fields) + " |")
    if not (decided or tasks or open_items):
        return "请在要求下方粘贴会议记录。离线演练可以直接使用「整理笔记」里的样例。"
    parts = []
    if decided:
        parts.append("### 结论\n" + "\n".join("- " + item for item in decided))
    if tasks:
        parts.append("### 下一步\n| 任务 | 负责人 | 截止时间 |\n|---|---|---|\n" + "\n".join(tasks))
    if open_items:
        parts.append("### 待确认问题\n" + "\n".join("- " + item + "？" for item in open_items))
    return "\n\n".join(parts)


def _agenda(text):
    length = re.search(r"(?<!\d)(\d{1,3})\s*分钟", text)
    if not length or not 15 <= int(length[1]) <= 180:
        return "请把慢请求分享的时长设为 15 到 180 分钟。"
    total = int(length[1])
    schedule = [
        (5, "复现问题", "在测试环境重放一次慢请求，记录请求 ID 和耗时。"),
        (15, "缩小范围", "按接口对比 P50 和 P95，判断慢请求是否集中在某一路径。"),
        (30, "定位耗时", "沿请求 ID 打开调用链，比较排队、数据库和下游调用的耗时。"),
        (40, "验证改动", "在同等并发下再次重放，比较前后 P95 和错误率。"),
        (45, "现场练习", "给出另一条调用链，请大家指出最慢的一段以及验证方法。"),
    ]
    rows = [f"### 如何定位慢请求 · {total} 分钟", "| 时间（分钟） | 环节 | 演示内容 |", "|---|---|---|"]
    start = 0
    for weight, title, detail in schedule:
        end = round(total * weight / 45)
        rows.append(f"| {start}–{end} | {title} | {detail} |")
        start = end
    return "\n".join(rows)


_LATENCY = r'''用标准库读取 `duration_ms` 列，按毫秒统计三个时长区间。保存为 `latency.py` 后，运行 `python latency.py` 做边界测试，或运行 `python latency.py requests.csv` 汇总文件。

```python
import csv
import sys
from io import StringIO


def summarize(stream):
    counts = {"<100": 0, "100–499": 0, "≥500": 0}
    for row in csv.DictReader(stream):
        ms = int(row["duration_ms"])
        if ms < 0:
            raise ValueError("时长不能为负数")
        label = "<100" if ms < 100 else "100–499" if ms < 500 else "≥500"
        counts[label] += 1
    return counts


if __name__ == "__main__":
    if len(sys.argv) == 1:
        sample = StringIO("duration_ms\n0\n99\n100\n499\n500\n")
        assert summarize(sample) == {"<100": 2, "100–499": 2, "≥500": 1}
        assert summarize(StringIO("duration_ms\n")) == {"<100": 0, "100–499": 0, "≥500": 0}
        print("测试通过")
    else:
        with open(sys.argv[1], encoding="utf-8-sig", newline="") as file:
            print(summarize(file))
```'''


def sample(text, prompts):
    if "上周" in text and "本周" in text and "加购" in text:
        return _shop(text, "晨会" in text or "简报" in text)
    if "晨会" in text or "简报" in text:
        for prior in reversed(prompts):
            if "上周" in prior and "本周" in prior and "加购" in prior:
                return _shop(prior, True)
            if "晨会" not in prior and "简报" not in prior:
                break
        return "请先在这个对话里发送「分析数据」的书店示例，再让我把结论写成晨会简报。"
    if "会议记录" in text and "待确认" in text:
        return _minutes(text)
    if "慢请求" in text and "分享" in text:
        return _agenda(text)
    if all(term in text.lower() for term in ("python", "csv", "时长")):
        if "duration_ms" in text and re.findall(r"\d+", text) == ["100", "100", "499", "500"]:
            return _LATENCY
        return ("离线示例支持 duration_ms 列和 100、500 毫秒两个分界点。"
                "请使用「编写代码」的原始示例，或接入模型自定义分组。")
    if "室内" in text:
        return ("室内版可以用一间能摆下四张圆桌的活动室。\n\n"
                "14:00 四组入座，各自选出主持人。\n14:20 轮换参加拼图、猜词和搭建挑战。\n"
                "15:30 分享成果，16:00 合影收尾。\n\n提前准备计时器、彩纸、桌签和饮用水。")
    elif "团建" in text:
        return ("周末半日团建 · 20 人\n\n09:30 在公园入口集合，分成四组，每组五人。\n"
                "10:00 沿步道完成三项团队寻宝任务。\n11:30 野餐，交换照片和故事。\n"
                "12:30 合影，收拾场地后返程。\n\n周五确认天气和饮食忌口，给无法长距离步行的同事准备轻松路线。")
    elif "周报" in text:
        return ("可以按三部分整理周报。\n\n1. 本周成果。对照上周计划，列出交付物和可核对的数字。\n"
                "2. 风险与协作。写清影响、需要谁协助，以及决定的截止时间。\n3. 下周重点。只保留三个最重要的目标。\n\n"
                "先收集任务清单、验收记录和待决事项，就能填入这份提纲。")
    elif "python" in text.lower() and "文件" in text:
        return ("用 pathlib 遍历当前目录，按扩展名归类，计算数量和字节数。\n\n"
                "from pathlib import Path\nfrom collections import defaultdict\n\n"
                "stats = defaultdict(lambda: [0, 0])\nfor p in Path('.').iterdir():\n"
                "    if p.is_file():\n        row = stats[p.suffix.lower() or '无扩展名']\n"
                "        row[0] += 1\n        row[1] += p.stat().st_size\n"
                "for ext, (count, size) in sorted(stats.items()):\n    print(ext, count, size)\n\n"
                "这个示例只统计当前层，未在你的设备上执行。")
    return ("当前是离线演练，支持书店数据、会议笔记、慢请求分享和 CSV 代码示例。"
            "新建对话后选择一个示例即可试用。自由问答需要在服务端接入模型。")
