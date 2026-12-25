"""Server configuration. Only the server environment holds provider credentials."""
import os
import socket
from dataclasses import dataclass, field
from pathlib import Path
from uuid import uuid4

from dotenv import load_dotenv

from .providers import BAILIAN, Gateway

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_MODEL = BAILIAN.model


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
    gateway: Gateway | None = field(default=None, repr=False)
    docker_loopback: bool = False

    @classmethod
    def read(cls, *, worker=False):
        load_dotenv(ROOT / ".env", override=False)
        get = os.getenv
        mode = get("IA_MODE", "demo").strip().lower()
        if mode == "bailian":
            raise ValueError("请将 IA_MODE=bailian 改为 IA_MODE=pi 和 IA_PROVIDER=bailian，并安装 Pi")
        if mode not in {"demo", "pi"}:
            raise ValueError("IA_MODE 请选择 demo 或 pi。服务商由 IA_PROVIDER 指定")
        embedded = get("IA_EMBED_WORKER", "1") == "1"
        gateway = Gateway.read(require_key=worker or embedded) if mode == "pi" else None
        db = get("IA_DATABASE_URL")
        if not db:
            folder = ROOT / "data"
            folder.mkdir(mode=0o700, exist_ok=True)
            db = f"sqlite:///{folder / 'chat.db'}"
        host = get("IA_WORKER_ID") or socket.gethostname()
        return cls(
            database=db, mode=mode, model=gateway.model if gateway else DEFAULT_MODEL,
            gateway=gateway,
            redis=get("IA_REDIS_URL", ""), kafka=get("IA_KAFKA_BOOTSTRAP", ""),
            topic=get("IA_KAFKA_TOPIC") or "interactive.events",
            access_token=get("IA_ACCESS_TOKEN", "").strip(),
            docker_loopback=get("IA_DOCKER_LOOPBACK") == "1",
            embedded=embedded,
            worker=f"{host[:78]}/{uuid4().hex[:12]}",
            lease_seconds=max(15, int(get("IA_LEASE_SECONDS", "45"))),
            timeout=max(30, int(get("IA_RUN_TIMEOUT", "300"))),
        )
