"""Run via python -I with only a format argument and bytes on stdin. No model or app imports."""
import io
import json
from pathlib import PurePosixPath
import re
import sys
from zipfile import ZipFile

MAX_BYTES = 30 * 1024 * 1024
MAX_CHARS = 1_500_000
MAX_PAGES = 500
MAX_CHUNKS = 5000
SPLIT = "headings-v1"


class Refused(ValueError):
    pass


def clean(s):
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\u200b-\u200f\u202a-\u202e\ufeff]", "", s).strip()


def pieces(text):
    while len(text) > 700:
        breaks = [m.end() for m in re.finditer(r"[。！？\n.?!； ]", text[420:700])]
        size = 420 + breaks[-1] if breaks else 700
        yield text[:size]
        text = text[size-56:]
    if text:
        yield text


def markdown(raw):
    try:
        body = raw.decode("utf-8-sig")
    except UnicodeError:
        raise Refused("Markdown 必须是 UTF-8 文本。") from None
    if ("\x00" in body or body.startswith(("%PDF-", "PK\x03\x04", "{\\rtf"))
            or re.match(r"\s*<(?:!doctype|html|script|svg|iframe)\b", body, re.I)):
        raise Refused("实际内容与 Markdown 格式不符。")
    head, fence, block, start, header = "", "", [], 0, ""
    last = 0
    for n, line in enumerate(body.splitlines(), 1):
        last = n
        stripped = line.strip()
        marker = re.match(r"^(\x60{3,}|~{3,})", stripped)
        title = re.match(r"^#{1,6}\s+(.+)", stripped) if not fence else None
        if not fence and (not stripped or title or marker or (block and sum(map(len, block)) > 600)):
            if block:
                yield head, f"第 {start} 行" if start == n-1 else f"第 {start}–{n-1} 行", "\n".join(block)
                block = []
            if not stripped or title:
                if title:
                    head = clean(title[1])[:240]
                header = ""
                continue
        if not fence and stripped.count("|") >= 2:
            if not header:
                header = stripped
            elif not block:
                block.append(header)
                start = n
        if not block:
            start = n
        block.append(line)
        if marker:
            if not fence:
                fence = marker[1]
            elif marker[1].startswith(fence):
                fence = ""
                yield head, f"第 {start}–{n} 行", "\n".join(block)
                block = []
    if fence:
        raise Refused("代码块未闭合，请先确认 Markdown 完整。")
    if block:
        yield head, f"第 {start} 行" if start == last else f"第 {start}–{last} 行", "\n".join(block)


def docx_text(raw):
    from docx import Document
    from docx.text.paragraph import Paragraph
    from lxml.etree import XMLParser, fromstring
    with ZipFile(io.BytesIO(raw)) as archive:
        members = archive.infolist()
        if (len(members) > 1500 or sum(m.file_size for m in members) > 64*1024*1024
                or len(set(archive.namelist())) != len(members)):
            raise Refused("DOCX 解压体积或部件数超出限制。")
        if "word/document.xml" not in archive.namelist():
            raise Refused("文件中缺少 Word 正文。")
        for m in members:
            name = m.filename.lower()
            if (m.flag_bits & 1 or m.filename.startswith("/") or ".." in PurePosixPath(name).parts
                    or "\\" in name or "vbaproject" in name or name.endswith(".bin")
                    or "embeddings/" in name):
                raise Refused("不支持加密、宏或嵌入式对象。")
            if name.endswith((".xml", ".rels")):
                xml = archive.read(m)
                if b"<!doctype" in xml.lower() or b"<!entity" in xml.lower():
                    raise Refused("拒绝包含外部实体的文档。")
                tree = fromstring(xml, parser=XMLParser(load_dtd=False, resolve_entities=False, no_network=True))
                if tree.getroottree().docinfo.doctype:
                    raise Refused("拒绝包含外部实体的文档。")
                if name.endswith(".rels") and any(x.get("TargetMode") == "External" and
                        not x.get("Type", "").endswith("/hyperlink") for x in tree):
                    raise Refused("请移除需要访问外部资源的字段。")
    doc = Document(io.BytesIO(raw))
    head = ""
    i, t = 0, 0
    for block in doc.iter_inner_content():
        if isinstance(block, Paragraph):
            i += 1
            text = block.text.strip()
            if block.style and block.style.name.startswith(("Heading", "标题")):
                head = clean(text)[:240]
                continue
            if text:
                yield head, f"第 {i} 段", text
        else:
            t += 1
            columns = []
            for n, row in enumerate(block.rows, 1):
                cells = [c.text.strip() for c in row.cells]
                if n == 1:
                    columns = cells
                elif any(cells):
                    yield head, f"表 {t} 第 {n} 行", " | ".join(
                        f"{k}={v}" for k, v in zip(columns, cells) if v)


def extract(suffix, raw):
    if not 1 <= len(raw) <= MAX_BYTES:
        raise Refused("文件为空或超过 30 MB。")
    pages = 0
    if suffix == ".md":
        parser, rows = "utf8-md-v1", markdown(raw)
    elif suffix == ".docx":
        import docx
        parser, rows = "docx-" + docx.__version__, docx_text(raw)
    elif suffix == ".pdf":
        import pypdf
        if not raw.startswith(b"%PDF-") or b"%%EOF" not in raw[-1024:]:
            raise Refused("PDF 格式不符或文件不完整。")
        pdf = pypdf.PdfReader(io.BytesIO(raw), strict=True)
        if pdf.is_encrypted:
            raise Refused("请先解除 PDF 加密。")
        pages = len(pdf.pages)
        if pages > MAX_PAGES or not pages:
            raise Refused("PDF 页数必须在 1 到 500 之间。")
        def page_text():
            for i, page in enumerate(pdf.pages, 1):
                content = clean(page.extract_text())
                if not content:
                    raise Refused(f"第 {i} 页没有文字，需要在内网完成文字识别。")
                yield "", f"第 {i} 页", content
        parser, rows = "pypdf-" + pypdf.__version__, page_text()
    else:
        raise Refused("只支持文字 PDF、DOCX 和 Markdown。")
    chunks, total = [], 0
    for head, location, body in rows:
        body = clean(body)
        if not body:
            continue
        total += len(body)
        if total > MAX_CHARS:
            raise Refused("提取的正文过长，请拆分文件。")
        for i, text in enumerate(pieces(body)):
            chunks.append(dict(heading=head, location=location + (f" · 片段 {i+1}" if i else ""),
                               content=text))
            if len(chunks) > MAX_CHUNKS:
                raise Refused("文档片段过多，请分成多个文件。")
    if not chunks or not any(re.search(r"\w", c["content"]) for c in chunks):
        raise Refused("没有可检索的正文，请检查文件或先完成文字识别。")
    return dict(parser=parser, split=SPLIT, pages=pages, chunks=chunks)


def isolate():
    # Defense in depth. Production runs this in a dedicated, network-denied parser container.
    import resource
    for kind, limit in [(resource.RLIMIT_CPU, 12), (resource.RLIMIT_FSIZE, 0),
                        (resource.RLIMIT_NOFILE, 48), (resource.RLIMIT_CORE, 0)]:
        _, hard = resource.getrlimit(kind)
        n = limit if hard == resource.RLIM_INFINITY else min(limit, hard)
        resource.setrlimit(kind, (n, n))
    if sys.platform.startswith("linux"):
        resource.setrlimit(resource.RLIMIT_AS, (768*1024*1024, 768*1024*1024))
    def prohibit(event, args):
        if event.startswith(("socket.", "subprocess.", "os.exec", "os.spawn", "os.fork", "os.system")):
            raise PermissionError("not allowed")
    sys.addaudithook(prohibit)


if __name__ == "__main__":
    try:
        isolate()
        result = extract(sys.argv[1], sys.stdin.buffer.read(MAX_BYTES+1))
    except Refused as exc:
        result = {"error": str(exc)}
    except Exception:
        result = {"error": "文件损坏、格式不符或内容超过解析限制。"}
    sys.stdout.buffer.write(json.dumps(result, ensure_ascii=False).encode("utf-8"))
