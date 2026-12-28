"""Anonymous, pinned GitHub documents. Only the sync process calls github_snapshot."""
from __future__ import annotations

import base64
from hashlib import sha256
import io
import json
import os
from pathlib import PurePosixPath
import re
from urllib.parse import quote
from zipfile import ZipFile, BadZipFile

from .parse_file import MAX_BYTES, Refused

MAX_FILES = 80
SUFFIXES = {".md", ".pdf", ".docx"}
SHA = re.compile(r"[0-9a-f]{40}")
BUNDLE = "ia-public-docs-v1"


class Denied(Refused):
    """Positive evidence of withdrawal. Revoke existing content before serving again."""


class Unavailable(Refused):
    """An outage does not establish that a repository was deleted."""


def check_path(name):
    if (not isinstance(name, str) or not 1 <= len(name) <= 384 or name.startswith("/")
            or "\\" in name or any(part.startswith(".") or not part for part in name.split("/"))
            or re.search(r"[\x00-\x1f\x7f:<>|\u202a-\u202e]", name)):
        raise Refused("文档路径不安全或长度超限。")
    suffix = PurePosixPath(name).suffix.lower()
    if suffix == ".doc":
        raise Refused("请先将旧版 Word 转为 DOCX。")
    if suffix not in SUFFIXES:
        raise Refused("只支持 PDF、DOCX、Markdown（.md）。")
    return suffix


def allowed(repository, branch, directory):
    key = f"{repository}@{branch}:{directory}"
    if (not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}/[a-zA-Z0-9_-][a-zA-Z0-9_.-]{0,94}", repository)
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_./-]{0,118}", branch)
            or not re.fullmatch(r"[A-Za-z0-9_-]+(/[A-Za-z0-9_-]+)*", directory)
            or ".." in branch or "//" in branch or len(directory) > 240
            or key not in os.getenv("IA_GIT_SOURCES", "Ztwo02/Interactive-Agent@main:docs").split(",")):
        raise Refused("来源未在允许的公开 GitHub 仓库、分支和目录清单中。")


def bundle(source, revision, files):
    """Write a reviewable archive with a single predecessor; no executable repository data."""
    out = io.BytesIO()
    manifest = dict(format=BUNDLE, repository=source.repository, branch=source.branch,
                    directory=source.directory, commit=revision, previous=source.revision,
                    public=True, files={k: sha256(v).hexdigest() for k, v in files.items()})
    with ZipFile(out, "w") as archive:
        archive.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, sort_keys=True))
        for name, data in files.items():
            archive.writestr(name, data)
    return out.getvalue()


def unbundle(source, raw):
    allowed(source.repository, source.branch, source.directory)
    try:
        with ZipFile(io.BytesIO(raw)) as archive:
            names = archive.namelist()
            if (len(names) > MAX_FILES + 1 or len(names) != len(set(names))
                    or archive.getinfo("manifest.json").file_size > 128_000
                    or sum(m.file_size for m in archive.infolist()) > MAX_BYTES
                    or any(m.flag_bits & 1 or (m.external_attr >> 16) & 0o170000 == 0o120000
                           or m.compress_type not in (0, 8) for m in archive.infolist())):
                raise Refused("离线包部件数量、格式或大小不合规。")
            doc = json.loads(archive.read("manifest.json"))
            if (doc.get("format") != BUNDLE or doc.get("public") is not True
                    or (doc["repository"], doc["branch"], doc["directory"]) != (
                        source.repository, source.branch, source.directory)
                    or not SHA.fullmatch(doc["commit"]) or not isinstance(doc["files"], dict)
                    or (source.revision != doc["commit"] and doc["previous"] != source.revision)
                    or set(doc["files"]) != set(names) - {"manifest.json"}):
                raise Refused("快照来源、清单或前序版本不匹配。")
            files = {}
            for path, expected in doc["files"].items():
                check_path(path)
                if not path.startswith(source.directory+"/"):
                    raise Refused("文件超出资料目录。")
                data = archive.read(path)
                if sha256(data).hexdigest() != expected:
                    raise Refused("快照文件摘要与清单不符。")
                files[path] = data
            return doc["commit"], files
    except Refused:
        raise
    except (ValueError, KeyError, BadZipFile, TypeError, AttributeError, RuntimeError) as exc:
        raise Refused("离线包损坏或缺少合法清单。") from exc


async def github_snapshot(source):
    """Only the anonymous GitHub REST API. No local git, shell, redirects, login or browser context."""
    import asyncio
    import aiohttp

    allowed(source.repository, source.branch, source.directory)
    root = "https://api.github.com/repos/" + source.repository
    async with aiohttp.ClientSession(trust_env=False, cookie_jar=aiohttp.DummyCookieJar(),
            headers={"User-Agent": "Interactive-Agent-public-docs", "Accept": "application/vnd.github+json"},
            timeout=aiohttp.ClientTimeout(total=18, sock_connect=5)) as client:
        async def fetch(suffix, limit=8*1024*1024, *, authoritative=False):
            async with client.get(root+suffix, allow_redirects=False) as response:
                if response.status in (401, 404, 410, 301, 302) and authoritative:
                    raise Denied("公开仓库或分支已删除、迁移或不再公开。")
                if response.status != 200:
                    raise Unavailable("公开来源暂时无法核对，请检查限流或网络。")
                raw = bytearray()
                async for piece in response.content.iter_chunked(65536):
                    raw.extend(piece)
                    if len(raw) > limit:
                        raise Refused("公开来源超过同步大小限制。")
                return json.loads(raw)
        try:
            async with asyncio.timeout(120):
                repo = await fetch("", authoritative=True)
                if (repo.get("private") is not False or repo.get("visibility") != "public"
                        or repo["full_name"].casefold() != source.repository.casefold()):
                    raise Denied("只允许匿名读取已确认公开的仓库。")
                ref = await fetch("/git/ref/heads/"+quote(source.branch, safe="/"), authoritative=True)
                sha = ref["object"]["sha"]
                if not SHA.fullmatch(sha) or ref["object"]["type"] != "commit":
                    raise Refused("无法固定到指定分支的提交。")
                if source.revision == sha:
                    return sha, None
                if source.revision:
                    # Reject rewrites and rollbacks. Operators can register a reviewed new source.
                    if not SHA.fullmatch(source.revision):
                        raise Refused("来源版本无法核对。")
                    comparison = await fetch(f"/compare/{source.revision}...{sha}?per_page=1")
                    if comparison.get("status") != "ahead":
                        raise Refused("公开分支历史不连续，请人工核对。")
                commit = await fetch("/git/commits/"+sha)
                tree = commit["tree"]["sha"]
                if commit["sha"] != sha or not SHA.fullmatch(tree):
                    raise Refused("提交与目录不匹配。")
                index = await fetch("/git/trees/"+tree+"?recursive=1")
                if index.get("truncated") is not False or index["sha"] != tree:
                    raise Refused("仓库目录不完整，拒绝部分发布。")
                chosen, total = [], 0
                for item in index["tree"]:
                    name = item["path"]
                    if (not name.startswith(source.directory+"/") or item["type"] != "blob"
                            or item["mode"] != "100644" or PurePosixPath(name).suffix.lower() not in SUFFIXES):
                        continue
                    check_path(name)
                    if not SHA.fullmatch(item["sha"]):
                        raise Refused("文档版本不合法。")
                    total += int(item["size"])
                    chosen.append(item)
                if len(chosen) > MAX_FILES or total > MAX_BYTES:
                    raise Refused("本目录超过 80 个文件或 30 MB。")
                files = {}
                for entry in chosen:
                    blob = await fetch("/git/blobs/"+entry["sha"], 45*1024*1024)
                    if blob.get("encoding") != "base64" or blob["sha"] != entry["sha"]:
                        raise Refused("公开文件版本校验失败。")
                    content = base64.b64decode("".join(blob["content"].split()), validate=True)
                    if len(content) != entry["size"]:
                        raise Refused("公开文件长度不匹配。")
                    files[entry["path"]] = content
                return sha, files
        except Refused:
            raise
        except (TimeoutError, aiohttp.ClientError, KeyError, ValueError, TypeError) as exc:
            raise Unavailable("同步暂时失败，保留仍在有效期内的已发布版本。") from exc
