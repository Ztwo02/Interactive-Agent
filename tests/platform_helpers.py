from contextlib import contextmanager
from dataclasses import replace
from secrets import token_urlsafe
from uuid import uuid4

from fastapi.testclient import TestClient

from backend.config import Settings
from backend.identity import bootstrap
from backend.main import create_app
from backend.migrate import initialize
from backend.store import Store

ROOT = "/api/v2"
P = ROOT + "/projects/orders"
STOCK = ROOT + "/projects/stock"


@contextmanager
def disposable(tmp_path):
    """Run an opt-in case only against a fresh dedicated test database."""
    import os
    from sqlalchemy import inspect
    from sqlalchemy.engine import make_url
    from backend.models import Base

    cfg = settings(tmp_path)
    url = os.getenv("IA_TEST_DATABASE_URL")
    if not url:
        yield cfg
        return
    addr = make_url(url)
    if addr.get_backend_name() != "mysql" or not (addr.database or "").lower().endswith("_test"):
        raise RuntimeError("需要专用的空 MySQL 测试库")
    cfg = replace(cfg, database=url)
    store = Store(cfg)
    try:
        if inspect(store.engine).get_table_names():
            raise RuntimeError("拒绝在非空库运行")
        try:
            yield cfg
        finally:
            Base.metadata.drop_all(store.engine)
    finally:
        store.engine.dispose()


def settings(tmp_path):
    return Settings(database=f"sqlite:///{tmp_path / 'platform.db'}", platform=True, mode="pi",
                    data_dir=str(tmp_path), embedded=False, origin="https://trial.internal", worker="api-a")


def seed(cfg):
    handle = Store(cfg)
    initialize(handle, explicit=True)
    password = token_urlsafe(20)
    owner = bootstrap(handle, "owner", "部署管理员", password)
    handle.engine.dispose()
    return owner, password


@contextmanager
def session(cfg, credentials=None):
    base = cfg.origin or "http://127.0.0.1"
    with TestClient(create_app(cfg), base_url=base, headers={"Origin": base},
                    client=("127.0.0.1", 15123)) as api:
        if credentials:
            sign_in(api, *credentials)
        yield api


def sign_in(api, login, password):
    r = api.post(ROOT+"/auth/login", json={"login": login, "password": password})
    assert r.status_code == 200, r.text
    api.headers["X-IA-CSRF"] = r.json()["csrf"]


def user(api, name="lin", roles=("member",), project=P, password=None):
    password = password or token_urlsafe(24)
    r = api.post(ROOT+"/users", json={"login": name, "name": name, "password": password, "department": "研发"})
    assert r.status_code == 201, r.text
    uid = r.json()["id"]
    r = api.put(project+"/members/"+uid, json={"version": 0, "roles": list(roles)})
    assert r.status_code == 200, r.text
    return uid, password


def chat(api, path=P, title="新对话"):
    response = api.post(path+"/sessions", json={"title": title})
    assert response.status_code == 201, response.text
    return response.json()["id"]


def send(api, sid, msg=None, *, key=None, path=P, **kwargs):
    route = "guidance" if "target_run_id" in kwargs else "messages"
    body = dict(kwargs)
    if msg is not None:
        body["text"] = msg
    return api.post(f"{path}/sessions/{sid}/{route}", headers={"Idempotency-Key": key or uuid4().hex}, json=body)
