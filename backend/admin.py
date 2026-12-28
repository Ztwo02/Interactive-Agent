"""Bootstrap from an operator terminal. Secrets are never command line arguments."""
import argparse
from getpass import getpass
import os

from .config import Settings
from .identity import bootstrap
from .project_api import NewProject, Setup
from .store import Store


def main():
    p = argparse.ArgumentParser()
    p.add_argument("action", choices=["init"])
    p.add_argument("--login", default="owner")
    p.add_argument("--name", default="部署管理员")
    p.add_argument("--project", default="orders")
    p.add_argument("--title", default="订单项目")
    p.add_argument("--examples", action="store_true")
    args = p.parse_args()
    store = Store(Settings.read())
    try:
        store.initialize()
        if not store.cfg.platform or store.cfg.restore:
            raise SystemExit("初始化需要可写的项目模式。")
        password_file = os.environ.get("IA_BOOTSTRAP_PASSWORD_FILE")
        if password_file:
            from pathlib import Path
            password = Path(password_file).read_text().rstrip("\r\n")
        else:
            password = getpass("首次登录密码（至少 12 位）：")
            if password != getpass("再输入一次："):
                raise SystemExit("密码不一致。")
        try:
            body = Setup(login=args.login, name=args.name, password=password)
            project = NewProject(id=args.project, name=args.title, examples=args.examples)
        except ValueError:
            raise SystemExit("请检查名称、项目编号和密码长度。") from None
        bootstrap(store, body.login, body.name, body.password, pid=project.id, title=project.name,
                  examples=project.examples)
        print("已创建首个个人账号和项目。")
    finally:
        store.engine.dispose()


if __name__ == "__main__":
    main()
