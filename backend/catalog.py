"""Built-in non-sensitive samples used by quickstart and the Pi qualification lab."""
from __future__ import annotations

from collections import Counter, defaultdict
import re

from .cluster import Cluster, inventory, public_observation, resolve
from .toolbox import Question, Target, ToolError, Toolbox

EXAMPLES = {
    "order-1": ("订单服务运维手册 · 测试环境", "第 1 节 · 副本调整",
                "测试环境订单服务 order-api（项目编号 order-test）的副本允许范围为 2 至 5。"
                "扩容前核对当前就绪副本、资源配额和自动扩缩容控制器，缩容前另须确认剩余容量。"
                "调整副本数必须经过审批，手册不授予执行权限。"),
    "order-2": ("订单服务运维手册 · 测试环境", "第 2 节 · 重启排查",
                "测试订单服务 order-api（项目编号 order-test）频繁重启时，先核对容器上次退出原因、重启次数、当前就绪状态及近期事件。"
                "历史探针告警不等于当前故障。滚动重启只用于已审批的测试目标。"),
    "delivery-1": ("交付指南 · 会话与消息", "第 1 节 · 等待与引导",
                   "引导消息使用独立的 Run ID，沿用正在处理该会话的进程。"
                   "now 在当前工具结束后的可处理边界优先进入，next 等待这一轮的工具和优先引导结束。"
                   "排队消息在前一项结束后按顺序执行，等待本身不产生模型请求。"),
    "delivery-2": ("交付指南 · 会话与消息", "第 2 节 · 恢复",
                   "MySQL 保存会话、队列与事件。Redis 用于唤醒工作进程，短时不可用时由数据库轮询补领。"
                   "写入后列表长度为 0 可能是通知已被消费，需按 Run 编号核对事件。"
                   "Kafka 用于异步订阅，按事件编号去重。无法确定是否送达时挂起待核查，不自动重发。"),
}


def terms(text):
    words = re.findall(r"[a-z0-9][a-z0-9_-]*|[\u3400-\u9fff]+", text.casefold())
    return Counter(t for word in words for t in
                   ([word] if word.isascii() or len(word) == 1 else
                    [word[i:i+2] for i in range(len(word)-1)]))


def samples(query):
    q = terms(query)
    scores = [(sum((q & terms(" ".join(row))).values()), key) for key, row in EXAMPLES.items()]
    output = []
    for score, key in sorted(scores, reverse=True):
        if score and len(output) < 2:
            title, location, text = EXAMPLES[key]
            output.append(dict(reference=key, title=title, location=location, text=text, version="sample-v1"))
    return {"sources": output}


class Evidence:
    """Explicit requests for evidence cannot be answered from the model's prior alone."""
    def __init__(self, targets):
        self.targets = targets
        self.needs = defaultdict(set)
        self.done = defaultdict(set)
        self.clarify = {}
        self.references = defaultdict(set)
        self.warnings = {}
        self.proposal = None
        self.windows = set()
        self.window_id = {}
        self.selected = {}

    def start(self, rid, text):
        question = text
        needs = self.needs[rid]
        if (re.search(r"手册|制度|文档|指南|知识库|资料|规程|规范|原文|规定|流程要求", question)
                and not re.search(r"不(?:用|要|必)?(?:查|看|参考|读)(?:手册|资料|文档)", question)):
            needs.add("knowledge_search")
        matches = [t.id for t in self.targets if any(
            s.casefold() in question.casefold() for s in (t.id, t.deployment, *t.aliases))]
        explicit = [t.id for t in self.targets if re.search(
            r"(?<![a-z0-9_-])" + re.escape(t.id) + r"(?![a-z0-9_-])", question, re.I)]
        if len(explicit) == 1:
            matches = explicit
        if len(matches) == 1:
            self.selected[rid] = matches[0]
        live = (re.search(r"现场|当前|现状|现在|实际|最近|目前|就绪|健康|异常|检查|核对|pod|自动扩缩容",
                          question, re.I) and not re.search(r"只(?:查|看|读)(?:手册|资料|文档)", question))
        window = bool(re.search(r"维护窗口|变更窗口", question))
        if window:
            if len(matches) != 1 and self.windows:
                self.clarify[rid] = sorted(self.windows)
                needs.clear()
                return "请用户明确要查询维护窗口的服务编号。"
            needs.add("maintenance_window")
            if not matches or matches[0] not in self.windows:
                return "本项目没有为该服务登记维护窗口工具，请说明缺少证据。"
            self.window_id[rid] = matches[0]
            if not re.search(r"就绪|健康|重启|副本|运行状态", question):
                live = False
        if (matches or re.search(r"(服务|集群|容器|副本|[Pp]od)", question)) and (live or not needs):
            if self.targets and not matches and live:
                self.clarify[rid] = [t.id for t in self.targets]
                needs.clear()
                return "请用户先指定唯一目标，不能猜测。"
            if len(matches) > 1 and len(explicit) != 1:
                needs.clear()
                self.clarify[rid] = matches
                return "目标重名，请用户从以下编号选择后再查询：" + "、".join(matches)
            if not self.targets:
                needs.add("ops_inspect")
                return "没有连接集群，如涉及现场，请如实回答没有现场数据。"
            if matches:
                needs.add("ops_inspect")
        if self.proposal and (hint := self.proposal(text)):
            needs.add("ops_inspect")
            first = "先查 knowledge_search，再" if "knowledge_search" in needs else ""
            parameters = hint.model_dump_json(exclude_none=True)
            return first + "调用 change_preview 读取现场并准备预览，参数为 " + parameters + "。只预览，不可提交。"
        if needs:
            return "本次要求先通过工具核实：" + "、".join(sorted(needs)) + "。请先调用工具，不得凭记忆回答。"
        return ""

    def accept(self, rid, name, result):
        if name == "change_preview" and result.get("observation"):
            self.done[rid].add("ops_inspect")
        if name in {"knowledge_search", "knowledge_open"}:
            if result.get("warning"):
                self.warnings[rid] = result["warning"]
            if name == "knowledge_search" and not result.get("sources"):
                return
            self.references[rid].update(s["reference"] for s in result.get("sources", []))
        self.done[rid].add(name)

    def missing(self, rid):
        return self.needs[rid] - self.done[rid]


def add_inspection(box, targets, lookup=None):
    box.proof = Evidence(targets)

    async def inspect(rid, args):
        if rid in box.proof.clarify:
            raise ToolError("目标不明确，请用户先选择服务编号。")
        options = await lookup(rid) if lookup else targets
        target = resolve(options, args.target)
        if rid in box.proof.selected and target.id != box.proof.selected[rid]:
            raise ToolError("该目标与当前输入指定的服务不一致。")
        report = public_observation(await Cluster(target).observe())
        if lookup and target not in await lookup(rid):
            raise ToolError("服务授权已经变化，请重新查询。")
        return {"observation": report}
    if targets:
        label = "；".join(f"{t.id}（{t.deployment}，{','.join(t.aliases)}）" for t in targets)
        box.add("ops_inspect", "只读查询测试服务当前副本、Pod、历史事件和自动扩缩容。"
                "target 填唯一目标编号。同名请先追问。可用编号：" + label, Target, inspect)


def sample_tools(targets=None):
    async def search(rid, args):
        return samples(args.query)
    box = Toolbox()
    box.add("knowledge_search", "检索手册、排查步骤或规范。query 填核心关键词，返回可定位的原文。",
            Question, search)
    add_inspection(box, targets if targets is not None else inventory("orders"))
    return box
