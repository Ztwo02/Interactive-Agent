"""Prepare two private files for the loopback-only Compose lab, without starting it."""
from pathlib import Path
import os
import secrets


def credentials():
    """Keep Compose's admin password separate from all application settings."""
    compose = {
        "TRIAL_ROOT": secrets.token_hex(24),
        "TRIAL_DB": secrets.token_hex(20),
        "TRIAL_REDIS": secrets.token_hex(20),
    }
    sql = f"mysql+pymysql://ia:{compose['TRIAL_DB']}@127.0.0.1:13416/ia_platform"
    app = {
        "IA_DATABASE_URL": sql + "?charset=utf8mb4",
        "IA_REDIS_URL": f"redis://:{compose['TRIAL_REDIS']}@127.0.0.1:16491/0",
        "IA_KAFKA_BOOTSTRAP": "127.0.0.1:29194",
        "IA_KAFKA_TOPIC": "ia.trial.metadata.v2",
    }
    return compose, app


def render_env(values):
    return "".join(f"{key}='{value}'\n" for key, value in values.items())


def create(path, content):
    """Do not follow a pre-existing symlink or overwrite an installation."""
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as output:
        output.write(content)


def prepare(root):
    template = (root / ".env.project.example").read_text(encoding="utf-8")
    settings = root / ".env"
    data = root / "data"
    trial = data / "trial"
    if settings.exists() or settings.is_symlink() or trial.exists() or data.is_symlink():
        raise FileExistsError("Use a fresh checkout")
    template = template.replace("IA_WORKSPACE=ia-personal", "IA_WORKSPACE=ia-trial")
    template = template.replace("IA_DATA_DIR=./data/private", "IA_DATA_DIR=./data/trial/documents")
    compose, app = credentials()
    data.mkdir(mode=0o700, exist_ok=True)
    trial.mkdir(mode=0o700)
    create(trial / "compose.env", render_env(compose))
    create(settings, template.rstrip() + "\n\n" + render_env(app))


if __name__ == "__main__":
    try:
        prepare(Path(__file__).resolve().parents[2])
    except FileExistsError:
        raise SystemExit("保留现有配置。首次配置请使用不含 .env 和 data/trial 的新目录。") from None
    print("已创建 .env 和 data/trial/compose.env。请勿提交或公开这些文件。")
