"""C01/C02. All fixtures are generated locally, with no converter, remote account or model."""
import asyncio
from dataclasses import replace
import io
from types import SimpleNamespace
from uuid import uuid4

import docx
from pypdf import PdfWriter
from pypdf.generic import DictionaryObject, NameObject, DecodedStreamObject
import pytest
from sqlalchemy import func, select

from backend import ingest, public_git
from backend.knowledge_models import Chunk
from platform_helpers import P, ROOT, STOCK, disposable, seed, session, settings

K = P+"/knowledge"


def pdf(text="One page of orders", *, password=None, pages=1):
    pdf = PdfWriter()
    for _ in range(pages):
        page = pdf.add_blank_page(275, 200)
        if text:
            stream = DecodedStreamObject()
            stream.set_data(f"BT /F1 10 Tf 10 100 Td ({text}) Tj ET".encode())
            page[NameObject("/Contents")] = pdf._add_object(stream)
            font = DictionaryObject({NameObject("/Type"):NameObject("/Font"),
                                     NameObject("/Subtype"):NameObject("/Type1"),
                                     NameObject("/BaseFont"):NameObject("/Helvetica")})
            fonts = DictionaryObject({NameObject("/F1"):font})
            page[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): fonts})
    if password:
        pdf.encrypt(password)
    buf = io.BytesIO()
    pdf.write(buf)
    return buf.getvalue()


def word():
    d = docx.Document()
    d.add_heading("处理流程", level=1)
    d.add_paragraph("核对订单号。")
    table = d.add_table(rows=2, cols=2)
    for row, pair in zip(table.rows, [("订单", "时限"), ("A1", "5 天")]):
        for cell, title in zip(row.cells, pair):
            cell.text = title
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()


@pytest.fixture
def owner(tmp_path):
    with disposable(tmp_path) as cfg:
        _, password = seed(cfg)
        with session(cfg, ("owner", password)) as api:
            yield api


def key():
    return {"Idempotency-Key": uuid4().hex}


def post(api, name, raw, *, head=None, source=None, path=K, private=False):
    fields = {"private": str(private)}
    if source:
        fields.update(source_id=source["id"], version=str(source["version"]))
    resp = api.post(path+"/files", data=fields, files={"file":(name,raw)}, headers=head or key())
    assert resp.status_code == 202, resp.text
    return resp.json()


def run(api, job, *, remote=False):
    assert asyncio.run(ingest.once(api.app.state.store, remote=remote))
    r = api.get(K+"/jobs/"+job["job_id"])
    assert r.status_code == 200, r.text
    return r.json()


def source(api, sid=None):
    return next(x for x in api.get(K+"/sources").json()["items"] if sid is None or x["id"] == sid)


def parts(api, doc):
    r = api.get(K+"/documents/"+doc["id"])
    assert r.status_code == 200, r.text
    return r.json()["items"]


def test_file_positions_versions_and_atomic_failure(owner):
    a = owner
    head = key()
    raw = "# 调度\n只读示例甲\n\n只读示例乙".encode()
    initial = post(a,"运行.md",raw,head=head)
    assert initial == post(a,"运行.md",raw,head=head)
    result = run(a, initial)
    assert result["result"]["indexed"] == 2
    s = source(a)
    first, second = parts(a, s["documents"][0])
    assert first["location"] == "第 2 行" and second["heading"]=="调度"
    url = P+"/citations/"+first["reference"]
    assert a.get(url).json()["text"]=="只读示例甲"
    assert run(a,post(a, "运行.md",b"\x00",source=s))["status"]=="failed"
    assert a.get(url).json()["updated"] is False
    assert run(a,post(a, "运行.md",b"v2 - valid",source=source(a)))["status"]=="published"
    old = a.get(url).json()
    assert old["updated"] and old["text"] == first["text"]
    assert parts(a, s["documents"][0])[0]["text"]=="v2 - valid"
    assert run(a,post(a, "运行.md",b"v2 - valid",source=source(a)))["status"] == "unchanged"
    assert a.post(ROOT+"/projects",json={"id":"stock","name":"库存"}).status_code==201
    assert a.get(STOCK+"/knowledge/jobs/"+initial["job_id"]).status_code==404
    assert a.get(STOCK+"/knowledge/documents/"+s["documents"][0]["id"]).status_code==404
    assert a.get(STOCK+"/citations/"+first["reference"]).status_code==404


def test_parsers_and_invalid_files(owner, monkeypatch):
    a = owner
    for name, raw in [("order.pdf", pdf()),("文档.docx",word())]:
        info = run(a,post(a,name,raw))
        assert info["status"]=="published",info
        rows = parts(a,source(a)["documents"][0])
        if name.endswith("docx"):
            assert "第 2 段" in rows[0]["location"] and rows[0]["heading"]=="处理流程"
            assert rows[1]["text"]=="订单=A1 | 时限=5 天"
        else:
            assert rows[0]["location"]=="第 1 页" and "orders" in rows[0]["text"]
    for i, (raw, issue) in enumerate([(b"bad","格式"),(pdf(None),"识别"),
                                     (pdf(password="abc"),"加密"),(pdf(None,pages=501),"500")]):
        result = run(a,post(a,f"bad-{i}.pdf",raw))
        assert result["status"]=="failed" and issue in result["error"],result
        assert not source(a)["documents"]
    assert a.post(K+"/files", files={"file":("a.doc",b"word")},headers=key()).status_code==422
    assert a.post(K+"/files",files={"file":("a.md",b"")},headers=key()).status_code==422
    assert run(a,post(a,"empty.md",b"# Header only"))["status"]=="failed"
    assert run(a,post(a,"bad.docx",b"zip"))["status"]=="failed"
    assert run(a,post(a,"code.md",b"## X\n~~~python\na=1\n~~~"))["status"]=="published"
    assert "2–4" in parts(a,source(a)["documents"][0])[0]["location"]
    from backend import knowledge_api
    monkeypatch.setattr(knowledge_api,"MAX_BYTES",4)
    assert a.post(K+"/files",files={"file":("big.md",b"12345")},headers=key()).status_code==413


def register(api):
    body=dict(name="测试文档",repository="Ztwo02/Interactive-Agent")
    r=api.post(K+"/sources",json=body,headers=key())
    assert r.status_code==201,r.text
    return r.json()


def snapshot(s, sha, files, *, previous=None):
    config=SimpleNamespace(**s)
    if previous is not None:
        config.revision=previous
    return public_git.bundle(config,sha*40,files)


def test_offline_snapshot_authority_order_rename_and_removal(owner):
    a=owner
    for invalid in ("git@github.com:other/x","localhost/x","Ztwo02/private"):
        assert a.post(K+"/sources",json={"name":"a","repository":invalid},headers=key()).status_code==422
    s=register(a)
    assert a.post(K+"/sources/"+s["id"]+"/sync",json={"version":1},headers=key()).status_code==403
    files={"docs/b.md":b"Alpha","docs/a.md":b"Beta"}
    archive=snapshot(s,"a",files)
    def publish(raw):
        return run(a, post(a,"archive.zip",raw,source=source(a)))
    assert publish(archive)["status"]=="published"
    s=source(a)
    assert publish(archive)["status"]=="unchanged"
    assert source(a)["expires_at"] == s["expires_at"]
    first, moved = [parts(a,x)[0] for x in s["documents"]]
    url=lambda item: P+"/citations/"+item["reference"]
    assert publish(snapshot(s,"b",{"docs/c.md":b"Alpha","docs/a.md":b"Two"}))["result"]["removed"]==1
    assert a.get(url(first)).json()["updated"] is True
    assert a.get(url(moved)).status_code==404
    assert publish(archive)["status"]=="failed"
    assert publish(snapshot(source(a),"c",{"docs/../secret.md":b"bad"}))["status"]=="failed"
    assert publish(snapshot(source(a),"d",{"docs/c.md":b"Alpha","docs/o.pdf":b"bad"}))["status"]=="failed"
    assert a.get(url(first)).status_code==404
    assert publish(snapshot(source(a),"e",{}))["status"]=="empty"
    assert source(a)["documents"]==[]


def test_job_public_verification_and_temporary_unavailability(tmp_path,monkeypatch):
    cfg=replace(settings(tmp_path),airgap=False)
    _,pw=seed(cfg)
    with session(cfg,("owner",pw)) as a:
        s=register(a)
        def sync(result):
            async def fake(row):
                assert row.id==s["id"]
                if isinstance(result,Exception):
                    raise result
                return result
            monkeypatch.setattr(ingest,"fetch_snapshot",fake)
            ack=a.post(K+"/sources/"+s["id"]+"/sync",json={"version":source(a)["version"]},headers=key())
            assert ack.status_code==202,ack.text
            return run(a,ack.json(),remote=True)
        job=sync(("a"*40,{"docs/f.md":b"public"}))
        assert job["status"]=="waiting"
        assert run(a,job)["status"]=="published"
        ref=parts(a,source(a)["documents"][0])[0]["reference"]
        assert sync(("a"*40,None))["status"]=="unchanged"
        assert sync(public_git.Unavailable("临时网络中断"))["status"]=="unavailable"
        assert a.get(P+"/citations/"+ref).is_success
        assert sync(public_git.Denied("仓库转为私有"))["status"]=="revoked"
        assert a.get(P+"/citations/"+ref).status_code==404
        with a.app.state.store.tx(False) as db:
            assert db.scalar(select(func.count(Chunk.id)).where(Chunk.content!=""))==0
