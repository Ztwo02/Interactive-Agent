"""C03. Fixed passage and excerpt evaluation. Never sends a generation request."""
import argparse
from collections import Counter
import json
from pathlib import Path
import statistics
import time

from backend import vectors
from backend.retrieval import Candidate, evaluate_sources, rank


def cases(labels, *, reserved=False):
    if reserved:
        offset = len(labels["answer"])
        for i, (question, _, _, fact) in enumerate(labels["reserved"], start=offset):
            yield ("reserved", question, "p"+str(i), fact)
        return
    for i, (question, title, body, fact) in enumerate(labels["answer"]):
        yield ("answer", question, "p"+str(i), fact)
    for group in ("missing", "forbidden", "conflict"):
        for q in labels[group]:
            yield group, q, None, None


def score(labels, *, dense, pace=.25, reserved=False):
    def encoded(t, query=False):
        if not dense:
            return None
        # A single short sequence on one CPU thread. Leave space between inferences.
        if pace:
            time.sleep(pace)
        return vectors.embed(t,query=query)
    passages = labels["answer"] + (labels["reserved"] if reserved else [])
    rows = [Candidate("p"+str(i),title,"",body,encoded(title+" "+body))
            for i, (_,title,body,_) in enumerate(passages)]
    for q in labels["conflict"]:
        for n in (20,35):
            body=q+"为 "+str(n)+"。"
            rows.append(Candidate(q+str(n),q, q, body, encoded(body)))
    # The supplementary integration suite exercises the real SQL permission checks.
    corpus = [("orders",row) for row in rows] + [
        ("outside",Candidate("private",q,q,"PRIVATE-DO-NOT-SHOW")) for q in labels["forbidden"]]
    visible = [r for p,r in corpus if p=="orders"]
    for group, question, expected, fact in cases(labels, reserved=reserved):
        start=time.monotonic()
        emb=encoded(question,True)
        embedding_time = max(0,time.monotonic()-start-(pace if dense else 0))
        for mode in (("keyword","vector","hybrid","rerank") if dense else ("keyword",)):
            t=time.monotonic()
            found = rank(question, visible, emb, mode=mode)
            offered = [dict(title=r.title,heading=r.heading,text=r.body) for r in found]
            warning = evaluate_sources(offered)
            best = offered[0]["text"] if offered else ""
            recalled = expected in [r.ref for r in found]
            supported = bool(found and fact and fact in best and found[0].ref==expected and not warning)
            elapsed=time.monotonic()-t+(embedding_time if mode!="keyword" else 0)
            ok = {"answer":supported,"reserved":supported,"missing":not found,"forbidden":not found,
                  "conflict":"冲突" in warning}[group]
            yield dict(mode=mode,group=group,q=question,hits=[r.ref for r in found],top5=recalled,
                       supported=supported,ok=ok,warning=warning,ms=round(elapsed*1000,2),
                       reason=None if ok else ("wrong_first" if recalled else "weak_or_missing_evidence"))


def summary(results):
    for mode in ("keyword","vector","hybrid","rerank"):
        subset = [r for r in results if r["mode"]==mode]
        if not subset:
            continue
        actual = Counter(r["group"] for r in subset if r["ok"])
        print(mode, dict(actual), "top5",sum(r["top5"] for r in subset),
              "median_ms",statistics.median(r["ms"] for r in subset))
        print("misses",[(r["q"],r["hits"][:2]) for r in subset if not r["ok"]][:10])


def main():
    p=argparse.ArgumentParser()
    p.add_argument("--out",type=Path,required=True)
    p.add_argument("--dense",action="store_true")
    p.add_argument("--reserved",action="store_true",help="Run only the held-out questions against the extended corpus")
    args=p.parse_args()
    if args.dense and not vectors.configured():
        p.error("请设置 IA_VECTOR_DIR 并先核对离线文件。")
    labels=json.loads(Path(__file__).with_name("knowledge_cases.json").read_bytes())
    rows=[]
    with args.out.open("x",encoding="utf-8") as f:
        for row in score(labels,dense=args.dense,reserved=args.reserved):
            f.write(json.dumps(row,ensure_ascii=False)+"\n")
            rows.append(row)
    summary(rows)


if __name__=="__main__":
    main()
