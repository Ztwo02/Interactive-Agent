"""Offline examples use the actual prompts shown by the web client."""
import asyncio
import html
import re
import subprocess
import sys
from pathlib import Path

import pytest

from backend.demo import sample
from backend.engine import Stopped, _history_prompt, run_demo


index = (Path(__file__).parents[1] / "frontend/index.html").read_text(encoding="utf-8")
examples = {name: html.unescape(prompt) for prompt, name in
            re.findall(r'data-prompt="([^"]+)">.*?</i>([^<]+)</button>', index)}
sales = examples["分析数据"]
brief = examples["写成晨会简报"]


def test_conversion_and_follow_up_use_the_edited_numbers():
    result = sample(sales, [])
    assert "| 加购率 | 20.0% | 18.0% | -2.0 个百分点 |" in result
    assert "| 加购到下单转化率 | 40.0% | 33.3% | -6.7 个百分点 |" in result
    assert "| 整体转化率 | 8.0% | 6.0% | -2.0 个百分点 |" in result
    assert "支付失败" in result
    edited = sales.replace("72 人", "108 人")
    assert "50.0% | +10.0 个百分点" in sample(edited, [])
    response = sample(brief, [sales, edited])
    assert "50.0%" in response and "商品页" in response and len(response) <= 80
    assert "请先" in sample(brief, [])
    assert "请先" in sample(brief, [sales, "换个话题"])


def test_demo_avoids_fabricated_values():
    assert "请先核对" in sample(sales.replace("72 人", "300 人"), [])
    assert "格式" in sample(sales.replace("72", "-1"), [])
    zero = sales.replace("216 人", "0 人").replace("72 人", "0 人")
    assert "分母为零" in sample(zero, [])
    assert "40.0% | — | —" in sample(zero, [])
    assert "离线演练" in sample("今晚的天气怎么样", [])


def test_minutes_keep_missing_owners_and_dates_blank():
    text = examples["整理笔记"].replace("小林", "小田").replace("周三", "周五")
    result = sample(text, [])
    assert "24 人" in result and "是否开放候补报名？" in result
    assert "| 发布报名页 | 小田 | 周五 |" in result
    assert "| 整理书单 | 阿宁 |  |" in result
    assert "| 准备签到表 |  |  |" in result


def test_agenda_keeps_all_time_slots_contiguous():
    text = examples["制定计划"]
    for duration in (15, 45, 60, 180):
        result = sample(text.replace("45", str(duration)), [])
        slots = [(int(a), int(b)) for a, b in re.findall(r"(\d+)–(\d+)", result)]
        assert len(slots) == 5 and slots[0][0] == 0 and slots[-1][1] == duration
        assert all(a < b for a, b in slots)
        assert all(a[1] == b[0] for a, b in zip(slots, slots[1:]))
    assert "15 到 180" in sample(text.replace("45", "600"), [])


def test_python_example_runs_as_printed(tmp_path):
    # Only run the fixed source literal shipped with this test suite.
    result = sample(examples["编写代码"], [])
    changed = examples["编写代码"].replace("duration_ms", "elapsed")
    assert "自定义分组" in sample(changed, [])
    script = tmp_path / "latency.py"
    script.write_text(result.split("```python\n")[1].split("\n```")[0])
    data = tmp_path / "requests.csv"
    data.write_text("duration_ms\n99\n100\n500\n999\n")

    def run(*args):
        return subprocess.run([sys.executable, "-I", script, *args], cwd=tmp_path,
                              text=True, capture_output=True, check=True, timeout=5).stdout

    assert "测试通过" in run()
    assert "{'<100': 1, '100–499': 1, '≥500': 2}" in run(data)


@pytest.mark.asyncio
async def test_demo_priority_order_and_no_fake_tokens(monkeypatch):
    monkeypatch.setenv("IA_DEMO_SECONDS", "0")
    controls = asyncio.Queue()
    events = []

    async def emit(rid, kind, data):
        events.append((rid, kind, data))

    for rid, priority in [("later", "next"), ("later", "next"), ("urgent", "now")]:
        controls.put_nowait({"run_id": rid, "priority": priority, "text": brief})
    await run_demo("host", sales, [], controls, emit)
    results = [(rid, data["subtype"]) for rid, kind, data in events if kind == "result"]
    assert results == [("host", "error_during_execution"), ("urgent", "success"), ("later", "success")]
    assert [rid for rid, kind, _ in events if kind == "written"] == ["later", "urgent"]
    for rid in ("later", "urgent"):
        assert "33.3%" in "".join(d["text"] for r, k, d in events if k == "delta" and r == rid)
    for _, kind, data in events:
        if kind == "result":
            assert data["input_tokens"] is None and data["output_tokens"] is None


@pytest.mark.asyncio
async def test_demo_honors_stop():
    control = asyncio.Queue()
    control.put_nowait({"stop": True})

    async def emit(rid, kind, data):
        assert kind != "result"

    with pytest.raises(Stopped):
        await run_demo("run", sales, [], control, emit)


def test_history_is_bounded_and_excludes_other_roles():
    history = [{"role": "user", "content": "oldest"},
               {"role": "assistant", "content": "x" * 24000},
               {"role": "system", "content": "ignored"}]
    prompt = _history_prompt("newest", history)
    assert "oldest" not in prompt and "ignored" not in prompt
    assert prompt.count("x") == 16000 and prompt.endswith("newest")
