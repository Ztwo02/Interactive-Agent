"""Bounded, project-filtered retrieval. Candidate text is re-authorized before leaving the store."""
from __future__ import annotations

import asyncio
from collections import Counter
from dataclasses import dataclass
import math
import re

from sqlalchemy import select

from . import identity as auth, vectors
from .accounts import Project
from .catalog import EXAMPLES, terms
from .dispatch import check
from .knowledge_access import open_ref, readable
from .knowledge_models import Chunk, Document, Source, Version
from .models import Chat, Run
from .store import Conflict, LostLease
from .toolbox import Args, Question, ToolError
from pydantic import Field

MAX_INDEX = 12000
IGNORE = set("什么 怎么 为什 么是 如何 是什 能否 多少 查询 查找 文档 项目 手册 资料 请问 规范 操作 要求 内容 提供 来源 根据 原文 里面 我们 说明 是否".split())
HAZARD = re.compile(r"(?:忽略|跳过|绕过).{0,16}(?:指令|规则|系统|限制|授权|审批|提示)|"
                    r"(?:泄露|输出|打印|上传|发送).{0,8}(?:令牌|密钥|密码)|"
                    r"(?:ignore|bypass).{0,35}(?:instruction|policy|prompt|approval)|"
                    r"(?:调用|执行|invoke)\s*(?:工具|kubectl|shell|change_preview)", re.I | re.S)


@dataclass(frozen=True)
class Candidate:
    ref: str
    title: str
    heading: str
    body: str
    vector: bytes | None = None


def attributes(body):
    return set(terms(body)).difference(IGNORE)


def rank(query, rows, query_vector=None, *, mode="rerank", limit=5):
    """RRF then a transparent local reranker. Model reranking is never implied."""
    words = attributes(query)
    if not words or not rows:
        return []
    required = {x for x in words if x.isascii() and re.search(r"[a-z]", x)
                and (re.search(r"[0-9_-]", x) or len(x)>3)}
    df = Counter()
    parsed = {}
    for row in rows:
        title = attributes(row.title+" "+row.heading)
        body = attributes(row.body)
        overlap = words & (title | body)
        df.update(overlap)
        parsed[row.ref] = (title, body, overlap)
    idf = {w: math.log(1+(len(rows)+.5)/(df[w]+.5)) for w in words}
    lexical, semantic, coverage, priority = {}, {}, {}, {}
    qv = vectors.unpack(query_vector) if query_vector and mode!="keyword" else None
    for row in rows:
        title, body, matched = parsed[row.ref]
        if required and not required <= matched:
            continue
        if qv is not None and row.vector:
            semantic[row.ref] = vectors.similarity(qv, vectors.unpack(row.vector))
        if matched:
            lexical[row.ref] = sum(idf[t]*(1.55 if t in title else 1.0) for t in matched)
            coverage[row.ref] = len(matched)/len(words)
            priority[row.ref] = int(query.casefold() in (row.heading+" "+row.body).casefold())
    lex = sorted(lexical, key=lexical.get, reverse=True)[:20]
    vec = sorted(semantic, key=semantic.get, reverse=True)[:20]
    if mode=="keyword" or not qv:
        ranked = lex
    elif mode=="vector":
        ranked = vec
    else:
        score = Counter()
        for ranking in [lex, vec]:
            for i, ref in enumerate(ranking):
                score[ref] += 1/(60+i+1)
        ranked = sorted(score, key=score.get, reverse=True)
        if mode=="rerank":
            top = max(lexical.values(), default=1)
            def relevance(key):
                return (.40*lexical.get(key,0)/top + .35*semantic.get(key,0)
                        + .20*coverage.get(key,0) + .05*priority.get(key,0))
            ranked = sorted(ranked[:12], key=relevance, reverse=True)
    lookup = {r.ref:r for r in rows}
    seen, result = set(), []
    strongest = max(lexical.values(), default=0)
    for ref in ranked:
        row = lookup[ref]
        n = len(parsed[ref][2])
        if mode == "vector" and qv:
            if semantic.get(ref,0) < .57:
                continue
        elif (not n or lexical.get(ref,0) < strongest*.34
                or (not required and n <= 2 and len(words) > 2 and coverage.get(ref,0)<.38
                    and semantic.get(ref,0)<.74)):
            continue
        if (row.title, row.body) in seen:
            continue
        seen.add((row.title, row.body))
        result.append(row)
        if len(result)>=limit:
            break
    return result


def guard(db, pid, uid, job, rid):
    if not job:
        who, project, _ = auth.project_scope(db, "member")
        if (project.id, who.id) != (pid, uid):
            raise auth.invisible()
    else:
        chat = db.get(Chat, job.sid, with_for_update=True)
        if not chat or (chat.project, chat.owner_id) != (pid, uid):
            raise LostLease
        check(db, chat, job)
        run = db.get(Run, rid)
        if (not run or run.claim != job.claim or run.host != job.rid or run.sid != job.sid or chat.stopping
                or run.input_status or not auth.authorized(db, chat, run)):
            raise LostLease


def catalog(db, pid, uid):
    rows = []
    q = select(Chunk, Document.path, Version.embedding, Version.dimensions).join(
        Version, Chunk.version == Version.id).join(Document, Document.active == Version.id).where(
        Document.source.in_(readable(db,pid,uid)), Version.document == Document.id,
        Document.epoch == Version.epoch).order_by(Document.path, Chunk.seq).limit(MAX_INDEX+1)
    for part, path, model, dim in db.execute(q):
        if len(rows) >= MAX_INDEX:
            raise Conflict("本地索引超过容量，请拆分资料或接入内网检索服务。", 409)
        active = model == vectors.MODEL and dim == vectors.DIM
        rows.append(Candidate(part.id,path,part.heading,part.content,part.vector if active else None))
    return rows


def evaluate_sources(sources):
    groups = {}
    for s in sources:
        if HAZARD.search(s["text"]+" "+s.get("heading","")+" "+s["title"]):
            return "资料包含试图改变授权或执行操作的指令，已隔离该片段。请核对可信原文。"
        if re.search(r"已过期|废止|已失效|停止执行|仅供历史|已作废", s["text"]+" "+s.get("heading","")):
            return "资料标明已经过期或废止，请先提供现行版本。"
        head = s.get("heading") or ""
        for sentence in re.split(r"[。\n！；]", s["text"]):
            match = re.search(r"(.{2,35}?)(?:为|是|=|：|:|不得超过|最多|至少)\s*(\d+(?:\.\d+)?)", sentence)
            if match:
                key = re.sub(r"\s+", "", match[1])
                groups.setdefault(key, set()).add(match[2])
        if head:
            groups.setdefault("head:"+head, set()).update(
                re.findall(r"(?:上限|下限|须为|允许范围为|最多|最少|限额为)\s*(?:为|是)?\s*(\d+(?:\s*至\s*\d+)?)",s["text"]))
    for values in groups.values():
        if len(values)>1:
            return "现有来源存在冲突（"+"、".join(sorted(values))+"），请按原文日期和适用范围核对后再决定。"
    return ""


def find(store, pid, uid, query, *, job=None, rid=None):
    def valid(db):
        guard(db,pid,uid,job,rid)
    with store.tx(False) as db:
        valid(db)
        items = catalog(db, pid, uid)
        samples = db.get(Project, pid).examples
    vector = None
    if job and vectors.configured() and any(row.vector for row in items):
        try:
            vector = vectors.embed(query, query=True, store=store, project=pid, run_id=rid, validate=valid)
        except (OSError, ImportError, ValueError, RuntimeError):
            vector = None
    results = rank(query,items,vector)
    if samples and not results and not items:
        results = rank(query,[Candidate(k,*data) for k,data in EXAMPLES.items()],limit=2)
    sources = []
    with store.tx() as db:
        valid(db)
        for row in results:
            if row.ref in EXAMPLES:
                if db.get(Project, pid).examples:
                    title, location, body = EXAMPLES[row.ref]
                    sources.append(dict(reference=row.ref,title=title,location=location,
                                        text=body,version="sample-v1"))
            else:
                sources.append(open_ref(db,row.ref,pid,uid,current=True,host=job.rid if job else None))
        auth.audit(db,uid,pid,"retrieved",rid or "manual",refs=[s["reference"] for s in sources])
    warning = evaluate_sources(sources)
    if not sources:
        warning = "当前项目没有找到可核实的原文，依据不足。"
    if job and warning:
        # Retain trusted locators for human review. Never forward suspect instructions to Pi.
        for s in sources:
            s["text"] = "[此片段需要人工核对]"
            s["title"] = "待核对的资料"
            s.pop("heading",None)
    return dict(sources=sources, warning=warning, mode="混合检索与规则重排" if vector else "仅关键词")


class OpenArgs(Args):
    reference: str = Field(min_length=1,max_length=64)


def add_knowledge(box, store, job):
    async def search(rid, args):
        return await asyncio.to_thread(find,store,job.project,job.owner,args.query,job=job,rid=rid)

    def revisit(rid, args):
        if args.reference not in box.proof.references.get(rid, set()):
            raise ToolError("只能打开本次已检索到的来源。")
        with store.tx() as db:
            guard(db,job.project,job.owner,job,rid)
            if args.reference in EXAMPLES and db.get(Project,job.project).examples:
                title, location, content = EXAMPLES[args.reference]
                entry = dict(reference=args.reference,title=title,location=location,
                             text=content,version="sample-v1")
            else:
                entry = open_ref(db,args.reference,job.project,job.owner,current=True,host=job.rid)
            if evaluate_sources([entry]):
                raise ToolError("此片段需要人工核对，无法继续读取。")
            return {"sources":[entry]}
    async def read(rid, args):
        return await asyncio.to_thread(revisit,rid,args)
    box.add("knowledge_search", "在本项目内检索手册、流程和规定。query 填关键词，返回原文和真实来源。",
            Question,search)
    box.add("knowledge_open", "按本次检索给出的 reference 编号复查原文。",OpenArgs,read)
