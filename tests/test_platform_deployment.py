"""Validate deployment privileges without contacting a cluster or printing a secret."""
import json
from pathlib import Path

import pytest
from sqlalchemy import create_engine

from backend.data_tls import enforce_database_tls, redis_options, broker_options
from backend.config import check_hosts
from deploy.platform.render import render


@pytest.fixture
def config():
    return json.loads((Path(__file__).resolve().parents[1]/"deploy/platform/example.json").read_bytes())


def deployments(c):
    return {row["metadata"]["name"][3:]:row["spec"] for row in render(c)["items"] if row["kind"]=="Deployment"}


def test_default_and_trial_boundaries(config):
    assert render(config,"base")["items"][1]["spec"]["podSelector"]=={}
    assert set(deployments(config))=={"api","worker","events","index"}
    config.update(enable_changes=True,vectors_claim="ia-vectors")
    for role,spec in deployments(config).items():
        p=spec["template"]["spec"]
        assert not p["automountServiceAccountToken"] and not p["enableServiceLinks"]
        assert p["securityContext"]["runAsNonRoot"]
        assert spec["replicas"]==(2 if role in ("api","worker","executor") else 1)
        c=p["containers"][0]
        assert {"name":"ORT_DISABLE_TELEMETRY","value":"1"} in c["env"]
        assert c["imagePullPolicy"]=="Never" and c["securityContext"]["readOnlyRootFilesystem"]
        assert c["securityContext"]["capabilities"]["drop"]==["ALL"]
        assert {c[t+"Probe"]["httpGet"]["path"] for t in ("startup","readiness","liveness")}=={
            "/startupz","/readyz","/livez"}
        secrets={v["secret"]["secretName"] for v in p["volumes"] if "secret" in v}
        secrets.update(v["valueFrom"]["secretKeyRef"]["name"] for v in c["env"]
                       if "secretKeyRef" in v.get("valueFrom",{}))
        for key,allowed in [("ia-writer",{"executor"}),("ia-reader",{"executor","api","worker"}),
                            ("ia-model",{"worker"}),("ia-redis",{"api","worker"}),("ia-broker",{"events"}),
                            ("ia-site",{"api"}),("ia-bootstrap",set())]:
            assert (key in secrets)==(role in allowed)
        assert "ia-"+role+"-sql" in secrets
        assert "IA_SYNC_URL" not in json.dumps(spec)
    for phase in ("init","upgrade"):
        job=render(config,phase)["items"][1]
        assert job["kind"]=="Job" and job["spec"]["backoffLimit"]==0
        assert ("ia-bootstrap" in json.dumps(job))==(phase=="init")


def test_exact_internal_destination_sets(config):
    config["network"]="standard"
    with pytest.raises(ValueError):
        render(config)
    config["endpoints"]["fetch"]=dict(ip="10.20.30.40",host="fetch.internal",port=8144)
    config["endpoints"]["target"]["ip"]=config["endpoints"]["model"]["ip"]
    items=render(config)["items"]
    for row in items:
        role=row["metadata"]["name"][3:]
        spec=row["spec"]
        if row["kind"]=="NetworkPolicy":
            assert (len(spec["ingress"])>0)==(role=="api")
            for rule in spec["egress"]:
                assert rule["to"][0]["ipBlock"]["cidr"].endswith("/32")
        if row["kind"]=="Deployment":
            assert ("IA_SYNC_URL" in json.dumps(spec))==(role=="sync")
            ips=[v["ip"] for v in spec["template"]["spec"]["hostAliases"]]
            assert len(ips)==len(set(ips))
            if role=="worker":
                merged=spec["template"]["spec"]["hostAliases"]
                assert any(set(v["hostnames"])=={"trial.internal","inference.internal"} for v in merged)
    config["network"]="isolated"
    with pytest.raises(ValueError):
        render(config)


def test_only_api_can_read_the_optional_metadata_snapshot(config):
    config["enable_changes"] = True
    for role, spec in deployments(config).items():
        pod = spec["template"]["spec"]
        app = pod["containers"][0]
        env = {e["name"]: e.get("value") for e in app["env"]}
        snapshots = [v["secret"] for v in pod["volumes"]
                     if v.get("secret", {}).get("secretName") == "ia-observations"]
        if role != "api":
            assert not snapshots and "IA_INSPECTION_FILE" not in env and "IA_PODS_FILE" not in env
            continue
        assert len(snapshots) == 1 and snapshots[0]["optional"] is True
        assert {t["key"] for t in snapshots[0]["items"]} == {"sample.json", "pods.json"}
        assert env["IA_INSPECTION_FILE"] == "/private/observations/sample.json"
        assert env["IA_PODS_FILE"] == "/private/observations/pods.json"
        assert not any(k.startswith("IA_OBSERVER_") for k in env)
        assert "IA_KAFKA_KEY" not in env
        assert any(v["mountPath"] == "/private/observations" and v["readOnly"]
                   for v in app["volumeMounts"])


@pytest.mark.parametrize("key,value",[("namespace","default"),("tls_data",False),("image","a:latest"),
                                      ("token","secret"),("origin","http://somewhere"),("enable_changes","yes")])
def test_invalid_deployment_fails(config,key,value):
    config[key]=value
    with pytest.raises(ValueError):
        render(config)


def test_tls_misconfiguration_is_never_retried_in_plaintext(monkeypatch):
    monkeypatch.setenv("IA_KAFKA_CERT","wrong-path")
    monkeypatch.delenv("IA_KAFKA_CA",raising=False)
    with pytest.raises(ValueError):
        broker_options()
    monkeypatch.setenv("IA_REDIS_CA","ca.crt")
    with pytest.raises(ValueError):
        redis_options("redis://redis.internal")
    with pytest.raises(ValueError):
        redis_options("rediss://redis.internal?ssl_cert_reqs=none")
    assert redis_options("rediss://redis.internal")["ssl_check_hostname"] is True
    monkeypatch.setenv("IA_MYSQL_CA","ca.crt")
    with pytest.raises(ValueError):
        enforce_database_tls(create_engine("mysql+pymysql://mysql.internal/app?ssl_disabled=1"))


def test_incomplete_host_aliases_block_worker_startup(config,tmp_path):
    config["endpoints"]["target"]["ip"]=config["endpoints"]["model"]["ip"]
    spec=deployments(config)["worker"]["template"]["spec"]
    expected=next(v["value"] for v in spec["containers"][0]["env"] if v["name"]=="IA_EXPECTED_HOSTS")
    hosts=tmp_path/"hosts"
    good="".join(v["ip"]+" "+" ".join(v["hostnames"])+"\n" for v in spec["hostAliases"])
    hosts.write_text(good)
    check_hosts(expected,hosts)
    for bad in (good.replace("inference.internal",""),good+"10.0.0.1 trial.internal\n",""):
        hosts.write_text(bad)
        with pytest.raises(RuntimeError,match="hostAliases"):
            check_hosts(expected,hosts)
