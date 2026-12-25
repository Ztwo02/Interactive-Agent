"""The default browser entry is private to the local machine and needs no token."""
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from backend.config import Settings
from backend.main import _docker_gateway, create_app


def workspace(tmp_path, peer="127.0.0.1", url="http://127.0.0.1:8000", **settings):
    cfg = Settings(database=f"sqlite:///{tmp_path / 'local.db'}", embedded=False, **settings)
    return TestClient(create_app(cfg), base_url=url, client=(peer, 42000))


@pytest.mark.parametrize(("peer", "url"), [
    ("127.0.0.1", "http://127.0.0.1:8000"),
    ("127.0.0.1", "http://localhost"),
    ("::1", "http://[::1]:8001"),
])
def test_local_access_across_clients_without_credentials(tmp_path, peer, url):
    with workspace(tmp_path, peer, url) as first:
        assert first.get("/api/config").status_code == 200
        created = first.post("/api/sessions", json={"title": "local"}, headers={"Origin": url})
        assert created.status_code == 201
        sid = created.json()["id"]
        assert not first.cookies
    with workspace(tmp_path, peer, url) as second:
        path = f"/api/sessions/{sid}"
        assert second.get(path).json()["title"] == "local"
        assert second.get(path + "/inspect/sql").status_code == 200
        assert second.get(path + "/events").status_code == 200
        assert second.get(path + "/queue").status_code == 200


@pytest.mark.parametrize("headers", [
    {"Origin": "http://127.0.0.1:9999"},
    {"Origin": "null"},
    {"Origin": "https://example.invalid"},
    {"Host": "example.invalid:8000"},
    {"Host": "example.invalid@127.0.0.1:8000"},
    {"Sec-Fetch-Site": "cross-site"},
])
def test_local_access_rejects_unrelated_origins(tmp_path, headers):
    with workspace(tmp_path) as client:
        assert client.post("/api/sessions", json={}, headers=headers).status_code == 403
        assert client.get("/api/sessions").json()["items"] == []


def test_docker_only_allows_an_explicitly_enabled_bridge(tmp_path, monkeypatch):
    monkeypatch.setattr("backend.main._docker_gateway", lambda: "172.18.0.1")
    with workspace(tmp_path, "172.18.0.1") as remote:
        assert remote.get("/api/config").status_code == 403
    with workspace(tmp_path, "172.18.0.1", docker_loopback=True) as local:
        assert local.get("/api/config").status_code == 200
        assert local.get("/api/config", headers={"Host": "api:8000"}).status_code == 403
    with workspace(tmp_path, "172.18.0.2", docker_loopback=True) as other:
        assert other.get("/api/config", headers={"X-Forwarded-For": "127.0.0.1"}).status_code == 403
        assert other.get("/api/sessions").status_code == 403
    with workspace(tmp_path, "192.0.2.42") as other:
        assert other.get("/api/config", headers={"Host": "localhost"}).status_code == 403


def test_opt_in_bearer_requires_a_trusted_caller_even_on_loopback(tmp_path):
    token = uuid4().hex
    with workspace(tmp_path, access_token=token, docker_loopback=True) as client:
        assert client.get("/api/config").status_code == 401
        headers = {"Authorization": f"Bearer {token}"}
        response = client.get("/api/config", headers=headers)
        assert response.status_code == 200
        assert token not in response.text


def test_docker_gateway_requires_one_valid_default_route(tmp_path):
    routes = tmp_path / "route"
    header = "Iface Destination Gateway Flags\n"
    route = "eth0 00000000 010012AC 0003\n"
    routes.write_text(header + route + "eth0 000012AC 00000000 0001\n")
    assert _docker_gateway(routes) == "172.18.0.1"
    for invalid in ["", "eth0 broken", "eth0 00000000 00000000 0001",
                    route + "eth1 00000000 01001FAC 0003\n"]:
        routes.write_text(header + invalid)
        with pytest.raises(RuntimeError):
            _docker_gateway(routes)
