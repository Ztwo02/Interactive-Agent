"""The only four public fields allowed to cross the sync boundary."""
from dataclasses import dataclass, asdict
import os
from pathlib import Path
import re

from .public_git import SHA, allowed, Refused


@dataclass(frozen=True)
class Ref:
    repository: str
    branch: str
    directory: str
    revision: str | None

    def __post_init__(self):
        if not all(isinstance(v, str) for v in (self.repository, self.branch, self.directory)):
            raise Refused("公开来源格式无效。")
        allowed(self.repository, self.branch, self.directory)
        if self.revision is not None and (not isinstance(self.revision, str) or not SHA.fullmatch(self.revision)):
            raise Refused("原公开提交号无效。")

    @classmethod
    def fields(cls, source):
        return asdict(cls(source.repository, source.branch, source.directory, source.revision))


def authorization():
    if os.environ.get("IA_NETWORK") != "standard":
        raise Refused("隔离部署禁止在线同步。")
    try:
        secret = Path(os.environ["IA_SYNC_TOKEN_FILE"]).read_text(encoding="ascii").strip()
    except (KeyError, OSError, UnicodeError):
        raise Refused("同步凭据不可用。") from None
    if not re.fullmatch(r"[A-Za-z0-9_-]{32,128}", secret):
        raise Refused("同步凭据不符合要求。")
    return "Bearer " + secret
