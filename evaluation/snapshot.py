"""Create an anonymous public document snapshot in the connected staging area."""
import argparse
import asyncio
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace

from backend.public_git import SHA, github_snapshot, bundle, unbundle


async def main():
    p = argparse.ArgumentParser()
    p.add_argument("--repository", default="Ztwo02/Interactive-Agent")
    p.add_argument("--branch", default="main")
    p.add_argument("--directory", default="docs")
    p.add_argument("--previous")
    p.add_argument("--out", type=Path, required=True)
    args = p.parse_args()
    if args.previous and not SHA.fullmatch(args.previous):
        p.error("请提供上次已导入的 40 位提交号。")
    source = SimpleNamespace(repository=args.repository, branch=args.branch,
                             directory=args.directory, revision=args.previous)
    commit, files = await github_snapshot(source)
    if files is None:
        print("已是当前公开版本。")
        return
    raw = bundle(source, commit, files)
    unbundle(source, raw)
    with args.out.open("xb") as out:
        out.write(raw)
    print(commit, len(files), sha256(raw).hexdigest())


if __name__ == "__main__":
    asyncio.run(main())
