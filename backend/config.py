"""Server configuration. Only the server environment holds provider credentials."""
import os
import socket
from dataclasses import dataclass, field
from pathlib import Path
from uuid import uuid4

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_MODEL = "deepseek-v4.1-flash-1214"


@dataclass(frozen=True)
class Settings:
    database: str = field(repr=False)
    mode: str = "demo"
    model: str = DEFAULT_MODEL
    redis: str = field(default="", repr=False)
    kafka: str = field(default="", repr=False)
    topic: str = "interactive.events"
    access_token: str = field(default="", repr=False)
    embedded: bool = True
    worker: str = ""
    lease_seconds: int = 45
    timeout: int = 300
    pods_file: str = field(default_factory=lambda: os.getenv("IA_PODS_FILE", ""), repr=False)

    @classmethod
    def read(cls):
        load_dotenv(ROOT / ".env", override=False)
        get = os.getenv
        mode = get("IA_MODE", "demo")
        if mode not in {"demo", "bailian", "pi"}:
            raise ValueError("IA_MODE 仅支持 demo、pi 或 bailian")
        if mode != "demo" and not get("DASHSCOPE_API_KEY", "").strip():
            raise ValueError("在线模式需要配置 DASHSCOPE_API_KEY")
        if not get("IA_BASE_URL"):
            os.environ.pop("IA_BASE_URL", None)
        db = get("IA_DATABASE_URL")
        if not db:
            folder = ROOT / "data"
            folder.mkdir(mode=0o700, exist_ok=True)
            db = f"sqlite:///{folder / 'chat.db'}"
        host = get("IA_WORKER_ID") or socket.gethostname()
        return cls(
            database=db, mode=mode, model=get("IA_MODEL") or DEFAULT_MODEL,
            redis=get("IA_REDIS_URL", ""), kafka=get("IA_KAFKA_BOOTSTRAP", ""),
            topic=get("IA_KAFKA_TOPIC") or "interactive.events",
            access_token=get("IA_ACCESS_TOKEN", "").strip(),
            embedded=get("IA_EMBED_WORKER", "1") == "1",
            worker=f"{host[:78]}/{uuid4().hex[:12]}",
            lease_seconds=max(15, int(get("IA_LEASE_SECONDS", "45"))),
            timeout=max(30, int(get("IA_RUN_TIMEOUT", "300"))),
        )
