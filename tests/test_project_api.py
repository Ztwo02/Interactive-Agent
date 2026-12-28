from dataclasses import replace
from uuid import uuid4

import pytest

from backend.dispatch import Dispatcher
from backend.store import LostLease
from platform_helpers import ROOT, P, STOCK, chat, seed, send, session, settings, sign_in, user


def test_single_local_bootstrap_and_no_shared_key(tmp_path):
    cfg = replace(settings(tmp_path), embedded=True, origin="", access_token="legacy")
    with session(cfg) as client:
        assert client.get("/api/entry").json()["setup"]
        body = dict(name="小林", login="lin", password=uuid4().hex)
        assert client.post(ROOT+"/auth/setup", json=body, headers={"origin": "https://wrong.invalid"}).status_code == 403
        r = client.post(ROOT+"/auth/setup", json=body)
        assert r.status_code == 201
        assert client.post(ROOT+"/auth/setup", json=body).status_code == 403
        assert not client.get("/api/entry").json()["setup"]
        assert client.get("/api/sessions", headers={"Authorization": "Bearer legacy"}).status_code == 404
        assert client.get(ROOT+"/me").json()["login"] == "lin"
        assert "httponly" in r.headers["set-cookie"].lower()
        assert "samesite=strict" in r.headers["set-cookie"].lower()
        assert r.headers["set-cookie"].startswith("ia-local-")


def test_personal_password_rotation_and_login_limits(tmp_path):
    cfg = settings(tmp_path)
    _, password = seed(cfg)
    with session(cfg, ("owner", password)) as a, session(cfg, ("owner", password)) as b:
        fresh = uuid4().hex
        route = ROOT + "/me/password"
        assert a.put(route, json={"current": "wrong", "password": fresh}).status_code == 403
        assert a.put(route, json={"current": password, "password": fresh}).is_success
        assert b.get(ROOT+"/me").status_code == a.get(ROOT+"/me").status_code == 401
        sign_in(a, "owner", fresh)
        for n in range(9):
            r = b.post(ROOT+"/auth/login", json={"login": "owner", "password": password})
            assert r.status_code == (401 if n < 8 else 429)
            assert password not in r.text
        assert a.get(ROOT+"/me").is_success


def test_private_https_expiry_csrf_and_disable(tmp_path):
    cfg = settings(tmp_path)
    root, secret = seed(cfg)
    with session(cfg, ("owner", secret)) as admin, session(cfg) as client:
        account_id, password = user(admin)
        assert client.get(ROOT+"/me").status_code == 401
        assert client.post(ROOT+"/auth/setup", json={"login":"lin", "name":"new", "password": secret}).status_code == 403
        r = client.post(ROOT+"/auth/login", json={"login": "lin", "password": password})
        assert r.status_code == 200 and "secure" in r.headers["set-cookie"].lower()
        assert r.headers["set-cookie"].startswith("__Host-ia=")
        assert client.post(P+"/sessions", json={}).status_code == 403
        client.headers["X-IA-CSRF"] = r.json()["csrf"]
        error = client.post(P+"/sessions", json={}, headers={"Origin": "http://trial.internal"})
        assert error.status_code == 403 and error.json()["trace_id"] == error.headers["X-Trace-ID"]
        assert client.post(ROOT+"/users", json={"login":"foo", "name":"test", "password":secret}).status_code == 403
        assert admin.patch(ROOT+"/users/"+root, json={"active": False}).status_code == 409
        assert admin.patch(ROOT+"/users/"+account_id, json={"active":False}).status_code == 200
        assert client.get(ROOT+"/me").status_code == 401
        assert admin.patch(ROOT+"/users/"+account_id, json={"active":True}).status_code == 200
        assert client.get(ROOT+"/me").status_code == 401
        sign_in(client, "lin", password)
        assert client.post(ROOT+"/auth/logout").status_code == 200
        assert client.get(P+"/sessions").status_code == 401


def test_mine_project_scoping_replay_inspection_and_lease(tmp_path):
    cfg = settings(tmp_path)
    uid, password = seed(cfg)
    marker = "only-orders-4f12"
    with session(cfg, ("owner", password)) as api, session(replace(cfg, worker="api-b")) as second:
        assert api.post(ROOT+"/projects", json={"id": "stock", "name": "库存"}).status_code == 201
        lin, code = user(api, roles=["member", "admin"])
        assert api.put(STOCK+"/members/"+lin, json={"roles":["member","approver"],"version":0}).status_code == 200
        sign_in(second, "lin", code)
        sid = chat(second, title=marker)
        row = send(second, sid, marker, key="ctrl").json()
        rid = row["run_id"]
        assert send(second, sid, marker, key="ctrl").json()["run_id"] == rid
        assert send(second, sid, "edited", key="ctrl").status_code == 409
        for path, client in ((STOCK, second), (P, api)):
            assert marker not in client.get(path+"/sessions").text
            for tail in ("", "/events", "/stream", "/inspect/sql", "/queue", "/queue/"+rid):
                response = client.get(path+"/sessions/"+sid+tail)
                assert response.status_code == 404 and marker not in response.text, tail
            assert send(client, sid, marker, key="ctrl", path=path).status_code == 404
            assert client.get(path+"/usage", params={"run_id":rid}).status_code == 404

        d = Dispatcher(api.app.state.store)
        job = d.claim("pod-one")
        assert job.rid == rid and job.project == "orders" and job.owner == lin
        d.emit(job, rid, "ready", {})
        assert second.put(P+"/members/"+lin, json={"roles":["member","approver"],"version":1}).status_code == 403
        assert api.put(P+"/members/"+lin, json={"roles":[],"version":1}).status_code == 200
        assert second.get(P+"/sessions/"+sid).status_code == 404
        assert second.get(STOCK+"/sessions").status_code == 200
        assert d.controls(job) == [{"stop":True}]
        with pytest.raises(LostLease):
            d.emit(job, rid, "delta", {"text":"late"})
        d.finish(job, "done")
        assert api.put(P+"/members/"+lin, json={"roles":["member"],"version":2}).status_code == 200
        recovered = second.get(P+"/sessions/"+sid).json()
        assert recovered["runs"][0]["status"] == "cancelled"
        assert not recovered["runs"][0]["answer"]


def test_identical_guidance_two_apis_provenance_cursor_and_usage(tmp_path):
    cfg = settings(tmp_path)
    _, password = seed(cfg)
    with session(cfg, ("owner", password)) as a, session(cfg, ("owner", password)) as b:
        sid = chat(a)
        rid = send(a, sid, "host").json()["run_id"]
        d = Dispatcher(a.app.state.store)
        job = d.claim("pod-a/123")
        d.emit(job, rid, "ready", {})
        first, second = [send(client, sid, "same", target_run_id=rid, priority=priority).json()["run_id"]
                         for client, priority in ((a,"next"), (b,"now"))]
        assert first != second
        for g in (first, second):
            assert d.controls(job)[0]["run_id"] == g
            d.emit(job,g,"written",{})
        for i in range(306):
            d.emit(job, rid, "delta", {"text": str(i)})
        d.emit(job,rid,"result",{"is_error":True, "error_code":"stream_incomplete"})
        for g in (second, first):
            d.emit(job,g,"echo",{})
            ids = dict(step_id=str(uuid4()), attempt_id=str(uuid4()))
            d.emit(job,g,"model_started",dict(ids,model="local",tools=[],reserve=500))
            d.emit(job,g,"model_finished",dict(ids, outcome="complete", input_tokens=40, output_tokens=5))
            d.emit(job,g,"delta",{"text":g})
            d.emit(job,g,"result",{"is_error":False})
        d.finish(job, "done")
        path = P+"/sessions/"+sid
        view = b.get(path).json()
        by_id = {r["id"]:r for r in view["runs"]}
        assert by_id[rid]["status"] == "failed"
        assert all(by_id[i]["answer"] == i and by_id[i]["status"] == "done" and
                   by_id[i]["worker_id"] == job.worker for i in (first,second))
        page = a.get(path+"/events").json()["items"]
        rest = b.get(path+"/events",params={"after":page[-1]["id"]}).json()["items"]
        assert len(page) == 256 and len(rest) > 50
        assert [e["id"] for e in page+rest] == list(range(1, view["cursor"]+1))
        usage = b.get(P+"/usage").json()
        assert usage["totals"]["generation"]["input_tokens"] == 80
        assert job.claim not in str(view)+str(usage)+str(page)


def test_queue_api_optimistic_order_conversion_and_limits(tmp_path):
    cfg = settings(tmp_path)
    _, password = seed(cfg)
    with session(cfg, ("owner", password)) as api:
        sid = chat(api)
        path = P+"/sessions/"+sid
        rid = send(api,sid,"A").json()["run_id"]
        d = Dispatcher(api.app.state.store)
        job = d.claim("pod-a")
        d.emit(job, rid, "ready", {})
        limits = api.get(P+"/limits").json()
        limits["queue_limit"] = 2
        assert api.put(P+"/limits",json=limits).status_code == 200
        assert api.put(P+"/limits",json=limits).status_code == 409
        x, y = [send(api,sid,msg).json()["run_id"] for msg in ("X","Y")]
        assert send(api,sid,"overflow").status_code == 429
        q = path+"/queue"
        version = api.get(q).json()["version"]
        assert api.get(q+"/"+x).json()["text"] == "X"
        assert api.patch(q+"/"+x,json=dict(text="new", version=version)).status_code == 200
        assert api.patch(q+"/"+x,json=dict(text="stale",version=version)).status_code == 409
        assert api.post(q+"/reorder",json=dict(run_ids=[y,x],version=version+1)).status_code == 200
        assert [v["id"] for v in api.get(q).json()["items"]] == [y,x]
        assert api.delete(q+"/"+y,params={"version":version+2}).status_code == 200
        guide = send(api,sid,run_id=x,target_run_id=rid,priority="now",version=version+3,key="convert")
        assert guide.status_code == 202 and guide.json()["run_id"] == x and guide.json()["text"]=="new"
        assert not api.get(q).json()["items"]
        assert send(api,sid,run_id=x,target_run_id=rid,priority="now",version=version+3,key="convert").json()["id"] == x


def test_lost_post_response_reconnect_same_message_and_guide_after_completion(tmp_path):
    cfg = settings(tmp_path)
    _, password = seed(cfg)
    with session(cfg, ("owner", password)) as a:
        sid = chat(a)
        path = P+"/sessions/"+sid
        rid = send(a, sid, "测试", key="original").json()["run_id"]
        d = Dispatcher(a.app.state.store)
        job = d.claim("pod-a/123")
        d.emit(job, rid, "ready", {})
        guide = dict(target_run_id=rid, priority="now", key="guide")
        gid = send(a, sid, "补充", **guide).json()["run_id"]
        assert d.controls(job)[0]["run_id"] == gid
        d.emit(job, gid, "written", {})
        d.emit(job, gid, "echo", {})
        d.emit(job, gid, "result", {"is_error":False})
        d.finish(job, "done")
        before = a.get(path).json()
    with session(cfg, ("owner", password)) as b:
        assert send(b, sid, "测试", key="original").json()["run_id"] == rid
        assert send(b, sid, "补充", **guide).json()["run_id"] == gid
        assert send(b, sid, "改写", **guide).status_code == 409
        assert b.get(path).json() == before
        assert not Dispatcher(b.app.state.store).claim("pod-b/234")
