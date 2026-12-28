"""Render a reviewable K8s List. No cluster access, secret values or automatic operations."""
from __future__ import annotations

import argparse
from ipaddress import ip_address, ip_network
import json
from pathlib import Path
import re
import sys

ENTRY = {
    "api":["uvicorn","backend.main:app","--host","0.0.0.0","--port","8443","--no-access-log",
           "--no-proxy-headers","--timeout-graceful-shutdown","25",
           "--ssl-certfile","/private/site/tls.crt","--ssl-keyfile","/private/site/tls.key"],
    "worker":["backend.worker"],
    "index":["backend.ingest"],
    "executor":["backend.executor"],
    "events":["backend.transport"],
    "sync":["backend.ingest","--public-sync"],
    "upgrade":["backend.migrate","upgrade"],
    "init":["backend.admin","init"],
}
ACCESS = {
    "api":["mysql","redis","target"], "worker":["mysql","redis","target","model"],
    "index":["mysql"], "executor":["mysql","target"], "events":["mysql","kafka"],
    "sync":["mysql","fetch"], "upgrade":["mysql"], "init":["mysql"],
}
HOST = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
PRIVATE = [ip_network(n) for n in ("10.0.0.0/8","172.16.0.0/12","192.168.0.0/16")]
FIELDS = set(json.loads(Path(__file__).with_name("example.json").read_text()))


def validate(c):
    if set(c) != FIELDS or c["network"] not in ("isolated","standard"):
        raise ValueError("Unexpected configuration keys or network profile")
    for key in ("namespace","cluster","workspace","release","ingress_namespace","objects_claim","vectors_claim"):
        if key=="vectors_claim" and c[key] is None:
            continue
        if not re.fullmatch(HOST,c[key]) or len(c[key])>48:
            raise ValueError("Invalid name: "+key)
    if c["namespace"] in ("default","kube-system","kube-public","kube-node-lease"):
        raise ValueError("Use a dedicated namespace")
    for key in ("enable_changes","enable_samples","tls_data"):
        if type(c[key]) is not bool:
            raise ValueError("Expected boolean: "+key)
    if not c["tls_data"] and not c["namespace"].startswith("ia-trial-"):
        raise ValueError("Unencrypted data plane is limited to ia-trial-* test environments")
    if not re.fullmatch(r"https://[a-z0-9.-]+(:[0-9]+)?",c["origin"]):
        raise ValueError("Expected HTTPS origin")
    if not re.fullmatch(r"[a-z0-9_./:-]+(?::[A-Za-z0-9._-]+|@sha256:[0-9a-f]{64})",c["image"]) or c["image"].endswith(":latest"):
        raise ValueError("Specify a versioned private image")
    if not re.fullmatch(r"[a-zA-Z0-9/_:.-]{1,160}",c["model"]) or "cloud" in c["model"].lower():
        raise ValueError("Specify an internal model")
    if not re.fullmatch(r"[a-zA-Z0-9_.-]{1,160}",c["topic"]):
        raise ValueError("Invalid Kafka topic")
    if type(c["model_tokens"]) is not int or not 64 <= c["model_tokens"] <= 1024:
        raise ValueError("Invalid token limit")
    endpoints = c["endpoints"]
    names = {"mysql","redis","kafka","model","target"}
    if c["network"]=="standard":
        names.add("fetch")
    if set(endpoints) != names:
        raise ValueError("Network profile and endpoints do not match")
    hosts = set()
    for name,ep in endpoints.items():
        if set(ep) != {"ip","port","host"} or not any(ip_address(ep["ip"]) in n for n in PRIVATE):
            raise ValueError("Only static private IPv4 endpoints are supported")
        if type(ep["port"]) is not int or not 1 <= ep["port"] <= 65535:
            raise ValueError("Invalid port")
        host = ep["host"]
        if host in hosts or not re.fullmatch(HOST+"(?:\\."+HOST+")*",host):
            raise ValueError("Use a distinct host alias per endpoint")
        if name in ("target","model","fetch") and not host.endswith((".local",".svc",".internal",".corp",".intranet",".lan")):
            raise ValueError("Invalid private host suffix")
        hosts.add(host)


def resource(api,kind,namespace,name,**fields):
    metadata = {"name":name}
    if namespace:
        metadata["namespace"] = namespace
    return dict(apiVersion=api,kind=kind,metadata=metadata,**fields)


def namespace(c):
    obj = resource("v1","Namespace",None,c["namespace"])
    obj["metadata"]["labels"] = {"pod-security.kubernetes.io/enforce":"restricted"}
    return obj


def label(role):
    return {"app.kubernetes.io/name":"interactive-agent","app.kubernetes.io/component":role}


def policy(c,role):
    endpoints = c["endpoints"]
    spec = dict(podSelector={"matchLabels":label(role)},policyTypes=["Ingress","Egress"],ingress=[],egress=[])
    if role=="api":
        spec["ingress"].append({"from":[{"namespaceSelector":{
            "matchLabels":{"kubernetes.io/metadata.name":c["ingress_namespace"]}}}],
            "ports":[dict(protocol="TCP",port=8443)]})
    for service in ACCESS[role]:
        ep = endpoints[service]
        spec["egress"].append(dict(to=[{"ipBlock":{"cidr":ep["ip"]+"/32"}}],
                                    ports=[dict(protocol="TCP",port=ep["port"])]))
    return resource("networking.k8s.io/v1","NetworkPolicy",c["namespace"],"ia-"+role,spec=spec)


def address(ep):
    return ep["host"]+":"+str(ep["port"])


def pod(c,role):
    endpoints = c["endpoints"]
    is_job = role in {"upgrade","init"}
    env, mounts, volumes = [], [], []
    params = dict(IA_PLATFORM="1", IA_MODE="pi", IA_PROVIDER="private", IA_EMBED_WORKER="0",
                  IA_WORKSPACE=c["workspace"], IA_CLUSTER_ID=c["cluster"], IA_NETWORK=c["network"],
                  IA_DATA_DIR="/data", IA_MODEL=c["model"], IA_DRAIN_SECONDS="65",
                  IA_PRIVATE_MODEL_URL="https://"+address(endpoints["model"])+"/v1",
                  IA_PRIVATE_MAX_TOKENS=str(c["model_tokens"]), HOME="/tmp",
                  OMP_NUM_THREADS="1", OPENBLAS_NUM_THREADS="1", TOKENIZERS_PARALLELISM="false",
                  ORT_DISABLE_TELEMETRY="1")
    def secret(key,name,field):
        env.append(dict(name=key,valueFrom={"secretKeyRef":dict(name=name,key=field)}))

    def mount(name,path,source,readonly=True):
        mounts.append(dict(name=name,mountPath=path,readOnly=readonly))
        volumes.append(dict(name=name,**source))

    def files(name):
        mount(name,"/private/"+name,{"secret":dict(secretName="ia-"+name,defaultMode=0o440)})

    mount("scratch","/tmp",{"emptyDir":{"sizeLimit":"192Mi"}},False)
    secret("IA_DATABASE_URL","ia-"+role+"-sql","url")
    if c["tls_data"]:
        files("database-ca")
        params["IA_MYSQL_CA"]="/private/database-ca/ca.crt"
    for key,field in (("IA_WORKER_ID","metadata.name"),("IA_POD_UID","metadata.uid")):
        env.append(dict(name=key,valueFrom={"fieldRef":dict(fieldPath=field)}))
    if not is_job:
        params.update(IA_KAFKA_BOOTSTRAP=address(endpoints["kafka"]), IA_KAFKA_TOPIC=c["topic"])
        if role!="api":
            params["IA_PROBE_PORT"]="8091"
    if role in ("api","index","sync"):
        mount("objects","/data",{"persistentVolumeClaim":dict(claimName=c["objects_claim"])},False)
    if role=="api":
        files("site")
        params["IA_ORIGIN"]=c["origin"]
        # A separate read-only operator may publish metadata. An empty volume is
        # valid. API pods never need the observer's SQL, Redis or broker credentials.
        mount("observations", "/private/observations", {"secret": {
            "secretName": "ia-observations", "defaultMode": 0o440, "optional": True,
            "items": [{"key": n, "path": n} for n in ("pods.json", "sample.json")],
        }})
        params.update(IA_INSPECTION_FILE="/private/observations/sample.json",
                      IA_PODS_FILE="/private/observations/pods.json")
    if role in ("api","worker"):
        secret("IA_REDIS_URL","ia-redis","url")
        if c["tls_data"]:
            files("redis-ca")
            params["IA_REDIS_CA"]="/private/redis-ca/ca.crt"
    if role in ("api","worker","executor"):
        files("reader")
        params["IA_TARGETS_FILE"]="/private/reader/targets.json"
    if role=="worker":
        files("model-ca")
        secret("IA_PRIVATE_MODEL_KEY","ia-model","key")
        params["IA_PRIVATE_CA"]="/private/model-ca/ca.crt"
    if role in ("worker","index") and c["vectors_claim"]:
        mount("vectors","/vectors",{"persistentVolumeClaim":dict(claimName=c["vectors_claim"],readOnly=True)})
        params["IA_VECTOR_DIR"]="/vectors"
    if role=="executor":
        files("writer")
        params["IA_EXECUTOR_TARGETS_FILE"]="/private/writer/targets.json"
    if role=="events" and c["tls_data"]:
        files("broker")
        params.update(IA_KAFKA_CA="/private/broker/ca.crt",IA_KAFKA_CERT="/private/broker/tls.crt",
                      IA_KAFKA_KEY="/private/broker/tls.key")
    if role=="sync":
        files("sync")
        params.update(IA_SYNC_URL="https://"+address(endpoints["fetch"]),IA_SYNC_CA="/private/sync/ca.crt",
                      IA_SYNC_TOKEN_FILE="/private/sync/token")
    if role in ("api","index","sync") and c["network"]=="standard":
        env.append(dict(name="IA_GIT_SOURCES",valueFrom={
            "configMapKeyRef":dict(name="ia-public-sources",key="allowlist")}))
    if role=="init":
        files("bootstrap")
        params["IA_BOOTSTRAP_PASSWORD_FILE"]="/private/bootstrap/password"
    env.extend(dict(name=k,value=v) for k,v in params.items())
    port = 8443 if role=="api" else 8091
    memory = {"worker":896,"api":512,"index":768,"sync":512}.get(role,320)
    args = ENTRY[role] + (["--examples"] if role=="init" and c["enable_samples"] else [])
    container = dict(name=role, image=c["image"],
        imagePullPolicy="Never" if c["network"]=="isolated" else "IfNotPresent",
        command=["python","-B","-m"],args=args,env=env,volumeMounts=mounts,
        resources=dict(requests={"cpu":"50m","memory":"112Mi"},
                       limits={"cpu":"1","memory":str(memory)+"Mi","ephemeral-storage":"512Mi"}),
        securityContext=dict(allowPrivilegeEscalation=False,readOnlyRootFilesystem=True,
                             capabilities={"drop":["ALL"]}))
    if not is_job:
        container["ports"]=[dict(name="health",containerPort=port)]
        for check,path,period,failures in [("startup","startupz",2,45),("readiness","readyz",8,2),
                                           ("liveness","livez",20,3)]:
            container[check+"Probe"]=dict(httpGet=dict(path="/"+path,port="health",
                scheme="HTTPS" if role=="api" else "HTTP"),periodSeconds=period,timeoutSeconds=4,
                failureThreshold=failures)
    labels = label(role)
    by_ip = {}
    for key in ACCESS[role]:
        endpoint = endpoints[key]
        by_ip.setdefault(endpoint["ip"],[]).append(endpoint["host"])
    aliases = [dict(ip=ip,hostnames=names) for ip,names in by_ip.items()]
    expected = {name:ip for ip,names in by_ip.items() for name in names}
    env.append(dict(name="IA_EXPECTED_HOSTS",value=json.dumps(expected,sort_keys=True)))
    spec = dict(automountServiceAccountToken=False, enableServiceLinks=False, hostAliases=aliases,
        dnsPolicy="None",dnsConfig={"nameservers":["127.0.0.1"],"options":[{"name":"attempts","value":"1"}]},
        terminationGracePeriodSeconds=80, restartPolicy="Never" if is_job else "Always",
        securityContext=dict(runAsNonRoot=True,runAsUser=10001,runAsGroup=10001,fsGroup=10001,
                             seccompProfile={"type":"RuntimeDefault"}),
        volumes=volumes,containers=[container])
    if role in ("worker","api","executor"):
        spec["affinity"]={"podAntiAffinity":{"preferredDuringSchedulingIgnoredDuringExecution":[
            {"weight":100,"podAffinityTerm":{"labelSelector":{"matchLabels":labels},
                                             "topologyKey":"kubernetes.io/hostname"}}]}}
    return dict(metadata={"labels":labels,"annotations":{"interactive-agent.io/release":c["release"]}},spec=spec)


def render(c,phase="services"):
    validate(c)
    ns=c["namespace"]
    parts=[]
    if phase=="base":
        parts=[namespace(c),resource("networking.k8s.io/v1","NetworkPolicy",ns,"deny-by-default",
                       spec=dict(podSelector={},policyTypes=["Ingress","Egress"]))]
    elif phase in ("upgrade","init"):
        parts=[policy(c,phase),resource("batch/v1","Job",ns,"ia-"+phase+"-"+c["release"],
                      spec=dict(backoffLimit=0,activeDeadlineSeconds=600,template=pod(c,phase)))]
    elif phase=="services":
        roles=["api","worker","index","events"]
        if c["enable_changes"]:
            roles.append("executor")
        if c["network"]=="standard":
            roles.append("sync")
        for role in roles:
            replicas=2 if role in ("api","worker","executor") else 1
            name="ia-"+role
            selector=dict(matchLabels=label(role))
            parts.append(policy(c,role))
            strategy=(dict(type="RollingUpdate",rollingUpdate=dict(maxUnavailable=0,maxSurge=1))
                      if replicas>1 else dict(type="Recreate"))
            parts.append(resource("apps/v1","Deployment",ns,name,spec=dict(replicas=replicas,
                selector=selector,template=pod(c,role),minReadySeconds=3,progressDeadlineSeconds=300,
                revisionHistoryLimit=3,strategy=strategy)))
            if replicas>1:
                parts.append(resource("policy/v1","PodDisruptionBudget",ns,name,
                                      spec=dict(selector=selector,minAvailable=1)))
        parts.append(resource("v1","Service",ns,"ia-api",spec=dict(selector=label("api"),
            ports=[dict(name="https",port=443,targetPort=8443)])))
    else:
        raise ValueError("Unknown installation phase")
    return {"apiVersion":"v1","kind":"List","items":parts}


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("profile",type=Path)
    parser.add_argument("phase",choices=["base","upgrade","init","services"])
    args=parser.parse_args()
    json.dump(render(json.loads(args.profile.read_bytes()),args.phase),sys.stdout,indent=2)
    print()
