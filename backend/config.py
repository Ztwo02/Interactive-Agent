"""Server configuration. Only the server environment holds provider credentials."""
import os
import json
import socket
from dataclasses import dataclass, field
from pathlib import Path
from uuid import uuid4

from dotenv import load_dotenv

from .providers import BAILIAN, Gateway

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_MODEL = BAILIAN.model


def check_hosts(expected, hosts=Path("/etc/hosts")):
    """The isolated K8s profile relies on explicit mappings and has no DNS fallback."""
    if not expected:
        return
    try:
        entries = json.loads(expected)
        seen = {}
        for line in hosts.read_text(encoding="utf-8").splitlines():
            fields = line.partition("#")[0].split()
            for alias in fields[1:]:
                seen.setdefault(alias.casefold(),set()).add(fields[0])
        if not entries or any(seen.get(name.casefold())!={ip} for name,ip in entries.items()):
            raise ValueError()
    except (AttributeError,ValueError,TypeError,OSError):
        raise RuntimeError("依赖服务地址与部署清单不一致，暂停启动。请核对 Pod 的 hostAliases。") from None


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
    platform: bool = False
    origin: str = ""
    workspace: str = "default"
    data_dir: str = field(default_factory=lambda: str(ROOT / "data"), repr=False)
    airgap: bool = True
    restore: bool = False
    pod_uid: str = ""
    cluster_id: str = ""
    inspection_file: str = field(default_factory=lambda: os.getenv("IA_INSPECTION_FILE", ""), repr=False)

    @classmethod
    def read(cls, *, worker=False):
        load_dotenv(ROOT / ".env", override=False)
        get = os.getenv
        platform = get("IA_PLATFORM") == "1"
        if platform:
            check_hosts(get("IA_EXPECTED_HOSTS"))
        mode = get("IA_MODE", "pi" if platform else "demo").strip().lower()
        if platform and mode != "pi":
            raise ValueError("项目模式需要 IA_MODE=pi 及内网模型。")
        if mode == "bailian":
            raise ValueError("请将 IA_MODE=bailian 改为 IA_MODE=pi 和 IA_PROVIDER=bailian，并安装 Pi")
        if mode not in {"demo", "pi"}:
            raise ValueError("IA_MODE 请选择 demo 或 pi。服务商由 IA_PROVIDER 指定")
        embedded = get("IA_EMBED_WORKER", "1") == "1"
        restoring = get("IA_RESTORE") == "1"
        gateway = Gateway.read(require_key=(worker or embedded) and not restoring) if mode == "pi" else None
        db = get("IA_DATABASE_URL")
        folder = Path(get("IA_DATA_DIR") or ROOT / "data").resolve()
        if not db:
            folder.mkdir(mode=0o700, exist_ok=True)
            db = f"sqlite:///{folder / ('private.db' if platform else 'chat.db')}"
        if platform and not embedded and db.startswith("sqlite"):
            raise ValueError("多进程平台需要共享 MySQL。")
        origin = get("IA_ORIGIN", "").rstrip("/")
        if platform and origin:
            from urllib.parse import urlsplit
            parsed = urlsplit(origin)
            if (parsed.scheme != "https" or not parsed.hostname or parsed.username is not None
                    or parsed.query or parsed.fragment or parsed.path):
                raise ValueError("IA_ORIGIN 应为完整 HTTPS 站点来源。")
        host = get("IA_WORKER_ID") or socket.gethostname()
        return cls(
            database=db, mode=mode, model=gateway.model if gateway else DEFAULT_MODEL,
            platform=platform, origin=origin, data_dir=str(folder),
            airgap=get("IA_NETWORK", "isolated") != "standard", restore=restoring,
            workspace=get("IA_WORKSPACE") or "default", pod_uid=get("IA_POD_UID", "")[:64],
            cluster_id=get("IA_CLUSTER_ID", "")[:64],
            gateway=gateway,
            redis=get("IA_REDIS_URL", ""), kafka=get("IA_KAFKA_BOOTSTRAP", ""),
            topic=get("IA_KAFKA_TOPIC") or ("ia.metadata.v2" if platform else "interactive.events"),
            access_token=get("IA_ACCESS_TOKEN", "").strip(),
            docker_loopback=get("IA_DOCKER_LOOPBACK") == "1",
            embedded=embedded,
            worker=f"{host[:78]}/{uuid4().hex[:12]}",
            lease_seconds=max(15, int(get("IA_LEASE_SECONDS", "45"))),
            timeout=max(30, int(get("IA_RUN_TIMEOUT", "300"))),
        )
