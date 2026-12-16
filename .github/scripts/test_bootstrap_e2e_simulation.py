#!/usr/bin/env python3
"""Simulador end-to-end offline dos workflows de bootstrap AWS EKS e OCI OKE.

Extrai os blocos run: reais de:
- .github/workflows/_reusable-k8s-bootstrap-aws.yml
- .github/workflows/_reusable-k8s-bootstrap-oci.yml
e executa todos os steps em sequencia contra mocks stateful locais (aws, kubectl,
helm, kustomize, oci, terraform, curl), validando cold start e reexecucao.
"""

import base64
import json
import os
import re
import stat
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path
from urllib.parse import parse_qsl, quote, unquote, urlsplit

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
AWS_WORKFLOW = REPO_ROOT / ".github/workflows/_reusable-k8s-bootstrap-aws.yml"
OCI_WORKFLOW = REPO_ROOT / ".github/workflows/_reusable-k8s-bootstrap-oci.yml"

SPECIAL_PG_PASSWORD = "P@ss&w#rd:100%?+=/!"
FAKE_AWS_KEY_ID = "ASIAIOSFODNN7EXAMPLE"
FAKE_AWS_SECRET = "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"
FAKE_AWS_SESSION = "FwoGZXIvYXdzEBYaDExampleSessionToken123456"
FAKE_GHCR_TOKEN = "ghp_ExampleMockTokenForOfflineSim9988"
FAKE_DD_API_KEY = "dd_example_mock_api_key_00112233"
FAKE_OCI_KEY_BODY = "MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSjAgEAAoIBAQC0"
FAKE_OCI_PRIVATE_KEY = (
    f"-----BEGIN PRIVATE KEY-----\\n{FAKE_OCI_KEY_BODY}\\n-----END PRIVATE KEY-----"
)
FAKE_ARGOCD_PW = "Argo@Admin#2026&!"
FAKE_GRAFANA_PW = "Grafana@Admin#2026%?"


def _write_executable(path: Path, content: str) -> None:
    path.write_text(content, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def _create_mock_binaries(mock_bin: Path, state_file: Path) -> None:
    """Cria mocks stateful para aws, kubectl, helm, kustomize, oci, terraform e curl."""
    common_lib = mock_bin / "_mock_state.py"
    common_lib.write_text(
        textwrap.dedent(
            """\
            import json
            import os
            from pathlib import Path

            STATE_PATH = Path(os.environ["MOCK_STATE_FILE"])

            def load_state():
                return json.loads(STATE_PATH.read_text(encoding="utf-8"))

            def save_state(state):
                STATE_PATH.write_text(json.dumps(state, indent=2), encoding="utf-8")

            def record_event(state, event):
                state.setdefault("events", []).append(event)
            """
        ),
        encoding="utf-8",
    )

    # Mock kubectl (stateful: namespaces, secrets, configmaps, pods, deployments, applications)
    _write_executable(
        mock_bin / "kubectl",
        textwrap.dedent(
            f"""\
            #!/usr/bin/env python3
            import base64
            import json
            import os
            import sys
            from pathlib import Path
            from urllib.parse import parse_qsl, unquote, urlsplit
            import yaml

            sys.path.insert(0, {str(mock_bin)!r})
            from _mock_state import load_state, save_state, record_event

            args = sys.argv[1:]
            state = load_state()

            # Extrai -n / --namespace se presente
            ns = "default"
            clean = []
            i = 0
            while i < len(args):
                if args[i] in ("-n", "--namespace") and i + 1 < len(args):
                    ns = args[i + 1]
                    i += 2
                elif args[i].startswith("--namespace="):
                    ns = args[i].split("=", 1)[1]
                    i += 1
                else:
                    clean.append(args[i])
                    i += 1

            def apply_obj(obj):
                if not isinstance(obj, dict) or not obj.get("kind"):
                    return
                kind = obj["kind"]
                meta = obj.get("metadata") or {{}}
                name = meta.get("name", "")
                obj_ns = meta.get("namespace") or ns
                if kind == "Namespace":
                    state["namespaces"][name] = True
                    record_event(state, f"k8s:namespace:{{name}}")
                elif kind == "Secret":
                    if obj_ns not in state["namespaces"]:
                        print(f'Error from server (NotFound): namespaces "{{obj_ns}}" not found', file=sys.stderr)
                        sys.exit(1)
                    data = dict(obj.get("data") or {{}})
                    for k, v in (obj.get("stringData") or {{}}).items():
                        data[k] = base64.b64encode(str(v).encode("utf-8")).decode("ascii")
                    state["secrets"][f"{{obj_ns}}/{{name}}"] = {{
                        "apiVersion": "v1",
                        "kind": "Secret",
                        "metadata": {{"name": name, "namespace": obj_ns}},
                        "type": obj.get("type", "Opaque"),
                        "data": data,
                    }}
                    record_event(state, f"k8s:secret:{{obj_ns}}/{{name}}")
                elif kind == "ConfigMap":
                    state["configmaps"][f"{{obj_ns}}/{{name}}"] = obj
                    record_event(state, f"k8s:configmap:{{obj_ns}}/{{name}}")
                elif kind == "Pod":
                    if obj_ns not in state["namespaces"]:
                        print(f'Error from server (NotFound): namespaces "{{obj_ns}}" not found', file=sys.stderr)
                        sys.exit(1)
                    state["pods"][f"{{obj_ns}}/{{name}}"] = obj
                    record_event(state, f"k8s:pod-create:{{obj_ns}}/{{name}}")
                elif kind == "Deployment":
                    # Verifica se Secrets obrigatorios ja existem no cold start
                    for container in (obj.get("spec", {{}}).get("template", {{}}).get("spec", {{}}).get("containers") or []):
                        for env_item in (container.get("env") or []):
                            sref = (env_item.get("valueFrom") or {{}}).get("secretKeyRef")
                            if sref and not sref.get("optional"):
                                req_key = f"{{obj_ns}}/{{sref['name']}}"
                                if req_key not in state["secrets"]:
                                    print(f"MOCK ERROR: Deployment {{name}} aplicado antes do Secret obrigatorio {{req_key}}", file=sys.stderr)
                                    sys.exit(1)
                    state["deployments"][f"{{obj_ns}}/{{name}}"] = {{
                        "metadata": {{"name": name, "namespace": obj_ns}},
                        "spec": {{"replicas": 1}},
                        "status": {{"readyReplicas": 1}},
                    }}
                    record_event(state, f"k8s:deployment:{{obj_ns}}/{{name}}")
                elif kind == "Application":
                    state["applications"][f"{{obj_ns}}/{{name}}"] = obj
                    record_event(state, f"k8s:application:{{obj_ns}}/{{name}}")
                    # Simula ArgoCD sincronizando os 3 deployments do overlay oci-prod
                    if name == "solidarytech-oci-prod":
                        for req_sec in ("solidarytech/ghcr-secret", "solidarytech/solidarytech-db-secret", "solidarytech/solidarytech-aws-credentials"):
                            if req_sec not in state["secrets"]:
                                print(f"MOCK ERROR: ArgoCD sincronizou solidarytech-oci-prod sem Secret {{req_sec}}", file=sys.stderr)
                                sys.exit(1)
                        state["configmaps"]["solidarytech/solidarytech-config"] = {{
                            "data": {{"AWS_REGION": "us-east-1"}}
                        }}
                        for dep in ("ngo-service", "donation-service", "volunteer-service"):
                            state["deployments"][f"solidarytech/{{dep}}"] = {{
                                "metadata": {{"name": dep, "namespace": "solidarytech"}},
                                "spec": {{"replicas": 1}},
                                "status": {{"readyReplicas": 1}},
                            }}

            cmd = clean[0] if clean else ""

            if cmd == "create" and len(clean) >= 3 and clean[1] == "namespace":
                target_ns = clean[2]
                if "--dry-run=client" in clean:
                    print(yaml.safe_dump({{"apiVersion": "v1", "kind": "Namespace", "metadata": {{"name": target_ns}}}}))
                else:
                    state["namespaces"][target_ns] = True
                    save_state(state)
                sys.exit(0)

            if cmd == "apply":
                f_idx = clean.index("-f")
                src = clean[f_idx + 1]
                raw = sys.stdin.read() if src == "-" else Path(src).read_text(encoding="utf-8")
                for doc in yaml.safe_load_all(raw):
                    apply_obj(doc)
                save_state(state)
                sys.exit(0)

            if cmd == "get":
                if "--raw=/readyz" in clean:
                    print("ok")
                    sys.exit(0)
                if len(clean) >= 2 and clean[1] == "nodes":
                    if "--no-headers" in clean:
                        print("node-1   Ready   <none>   10m   v1.32.0")
                        print("node-2   Ready   <none>   10m   v1.32.0")
                    else:
                        print(json.dumps({{
                            "items": [
                                {{"metadata": {{"name": "node-1"}}, "spec": {{"providerID": "aws:///us-east-1a/i-0node1111"}}, "status": {{"nodeInfo": {{"architecture": "amd64"}}, "conditions": [{{"type": "Ready", "status": "True"}}]}}}},
                                {{"metadata": {{"name": "node-2"}}, "spec": {{"providerID": "aws:///us-east-1b/i-0node2222"}}, "status": {{"nodeInfo": {{"architecture": "arm64"}}, "conditions": [{{"type": "Ready", "status": "True"}}]}}}},
                            ]
                        }}))
                    sys.exit(0)
                if len(clean) >= 3 and clean[1] == "secret":
                    sec_name = clean[2]
                    sec = state["secrets"].get(f"{{ns}}/{{sec_name}}")
                    if sec is None:
                        if "--ignore-not-found" in clean:
                            sys.exit(0)
                        print(f'Error from server (NotFound): secrets "{{sec_name}}" not found', file=sys.stderr)
                        sys.exit(1)
                    print(json.dumps(sec))
                    sys.exit(0)
                if len(clean) >= 3 and clean[1] == "configmap":
                    cm_name = clean[2]
                    cm = state["configmaps"].get(f"{{ns}}/{{cm_name}}")
                    if cm is None:
                        print(f'Error from server (NotFound): configmaps "{{cm_name}}" not found', file=sys.stderr)
                        sys.exit(1)
                    print(cm.get("data", {{}}).get("AWS_REGION", ""))
                    sys.exit(0)
                if len(clean) >= 3 and clean[1] == "deployment":
                    dep_name = clean[2]
                    dep = state["deployments"].get(f"{{ns}}/{{dep_name}}")
                    if dep is None:
                        print(f'Error from server (NotFound): deployments.apps "{{dep_name}}" not found', file=sys.stderr)
                        sys.exit(1)
                    print(json.dumps(dep))
                    sys.exit(0)
                if len(clean) >= 3 and clean[1] == "service":
                    print(json.dumps({{"status": {{"loadBalancer": {{"ingress": [{{"hostname": "mock-lb.solidarytech.local"}}]}}}}}}))
                    sys.exit(0)
                if len(clean) >= 3 and clean[1] == "crd":
                    sys.exit(0)

            if cmd == "patch":
                record_event(state, f"k8s:patch:{{ns}}/{{clean[1]}}/{{clean[2]}}")
                save_state(state)
                sys.exit(0)

            if cmd == "delete":
                if len(clean) >= 3 and clean[1] == "pod":
                    state["pods"].pop(f"{{ns}}/{{clean[2]}}", None)
                    record_event(state, f"k8s:pod-delete:{{ns}}/{{clean[2]}}")
                    save_state(state)
                sys.exit(0)

            if cmd == "wait":
                sys.exit(0)

            if cmd == "exec":
                pod_name = clean[1]
                pod = state["pods"].get(f"{{ns}}/{{pod_name}}")
                if not pod:
                    print(f"Pod {{pod_name}} not found", file=sys.stderr)
                    sys.exit(1)
                sec = state["secrets"].get(f"{{ns}}/solidarytech-db-secret")
                if not sec:
                    print("Secret solidarytech-db-secret missing for probe pod", file=sys.stderr)
                    sys.exit(1)
                decoded = {{k: base64.b64decode(v).decode("utf-8") for k, v in sec["data"].items()}}
                sep = clean.index("--")
                shell_cmd = " ".join(clean[sep + 1:])
                if "nc -zv" in shell_cmd:
                    assert decoded["POSTGRES_HOST"] == state["expected_pg_host"]
                    assert decoded["POSTGRES_PORT"] == "5432"
                    record_event(state, "probe:tcp")
                elif "pg_isready" in shell_cmd:
                    assert "PGSSLMODE=require" in shell_cmd
                    record_event(state, "probe:tls")
                elif "psql" in shell_cmd:
                    if "NGO_DATABASE_URL" in shell_cmd:
                        for key, db_path in (("NGO_DATABASE_URL", "/ngos"), ("DONATION_DATABASE_URL", "/donations")):
                            parts = urlsplit(decoded[key])
                            assert parts.scheme == "postgresql"
                            assert parts.hostname == state["expected_pg_host"]
                            assert parts.port == 5432
                            assert parts.path == db_path
                            assert unquote(parts.password or "") == state["expected_pg_password"]
                            params = dict(parse_qsl(parts.query))
                            assert params.get("sslmode") == "require"
                            assert params.get("connect_timeout") == "10"
                        record_event(state, "probe:dsn-auth")
                    else:
                        assert decoded["POSTGRES_PASSWORD"] == state["expected_pg_password"]
                        record_event(state, "probe:postgres-auth")
                save_state(state)
                sys.exit(0)

            if cmd == "annotate":
                record_event(state, f"k8s:annotate:{{ns}}/{{clean[2]}}")
                save_state(state)
                sys.exit(0)

            if cmd == "rollout":
                sub = clean[1]
                targets = [t for t in clean[2:] if not t.startswith("-")]
                for t in targets:
                    record_event(state, f"k8s:rollout-{{sub}}:{{ns}}/{{t}}")
                save_state(state)
                sys.exit(0)

            sys.exit(0)
            """
        ),
    )

    # Mock aws CLI (stateful: STS, EKS, EC2, DynamoDB, SSM with real RSA keypair)
    _write_executable(
        mock_bin / "aws",
        textwrap.dedent(
            f"""\
            #!/usr/bin/env python3
            import base64
            import json
            import os
            import re
            import subprocess
            import sys
            import tempfile
            from pathlib import Path

            sys.path.insert(0, {str(mock_bin)!r})
            from _mock_state import load_state, save_state, record_event

            args = sys.argv[1:]
            state = load_state()
            svc = args[0]
            op = args[1]

            def get_opt(flag, default=""):
                if flag in args:
                    idx = args.index(flag)
                    if idx + 1 < len(args):
                        return args[idx + 1]
                return default

            if svc == "sts" and op == "get-caller-identity":
                print(json.dumps({{
                    "UserId": "AROAEXAMPLE:mock",
                    "Account": "123456789012",
                    "Arn": "arn:aws:sts::123456789012:assumed-role/voclabs/mock",
                }}))
                sys.exit(0)

            if svc == "iam" and op == "get-role":
                print(json.dumps({{"Role": {{"Arn": "arn:aws:iam::123456789012:role/LabRole"}}}}))
                sys.exit(0)

            if svc == "eks":
                if op == "list-clusters":
                    print(json.dumps({{"clusters": ["solidarytech-eks-primary"]}}))
                elif op == "describe-cluster":
                    q = get_opt("--query")
                    if q == "cluster.resourcesVpcConfig.clusterSecurityGroupId":
                        print("sg-0a1b2c3d4e5f0001")
                    elif q == "cluster.resourcesVpcConfig.securityGroupIds[]":
                        print("sg-0a1b2c3d4e5f0002")
                    else:
                        print(json.dumps({{
                            "cluster": {{
                                "name": "solidarytech-eks-primary",
                                "status": "ACTIVE",
                                "endpoint": "https://eks.mock.local",
                                "tags": {{"Project": "SolidaryTech"}},
                                "resourcesVpcConfig": {{
                                    "vpcId": "vpc-0mock1234",
                                    "clusterSecurityGroupId": "sg-0a1b2c3d4e5f0001",
                                    "securityGroupIds": ["sg-0a1b2c3d4e5f0002"],
                                }},
                            }}
                        }}))
                elif op == "update-kubeconfig":
                    kc = Path(get_opt("--kubeconfig"))
                    kc.parent.mkdir(parents=True, exist_ok=True)
                    kc.write_text("apiVersion: v1\\nkind: Config\\n", encoding="utf-8")
                    record_event(state, "aws:eks-update-kubeconfig")
                    save_state(state)
                elif op == "list-nodegroups":
                    print("solidarytech-eks-primary-workers")
                elif op == "wait":
                    pass
                sys.exit(0)

            if svc == "ec2":
                if op == "describe-vpcs":
                    q = get_opt("--query")
                    if q == "Vpcs[0].CidrBlock":
                        print("10.20.0.0/16")
                    else:
                        print(json.dumps({{"Vpcs": [{{"VpcId": "vpc-0mock1234", "State": "available", "CidrBlock": "10.20.0.0/16"}}]}}))
                elif op == "describe-instances":
                    q = get_opt("--query")
                    joined = " ".join(args)
                    if "Name=tag:eks:cluster-name" in joined and "Values=stopped" in joined:
                        print("None")
                    elif "Name=tag:eks:cluster-name" in joined:
                        print("sg-0a1b2c3d4e5f0003")
                    elif q == "Reservations[0].Instances[0].PrivateIpAddress":
                        print(state["expected_pg_host"])
                    elif "SecurityGroups" in q:
                        print("sg-0a1b2c3d4e5f9999")
                    else:
                        print(json.dumps({{
                            "Reservations": [{{
                                "Instances": [{{
                                    "InstanceId": "i-0pgreplica12345",
                                    "State": {{"Name": state["ec2_state"]}},
                                    "LaunchTime": "2026-12-16T10:00:00+00:00",
                                    "PrivateIpAddress": state["expected_pg_host"],
                                    "PublicIpAddress": "52.54.174.238",
                                    "VpcId": "vpc-0mock1234",
                                    "SecurityGroups": [
                                        {{"GroupId": "sg-0a1b2c3d4e5f0000", "GroupName": "other-sg"}},
                                        {{"GroupId": "sg-0a1b2c3d4e5f9999", "GroupName": "solidarytech-sg-pg-replica"}},
                                    ],
                                    "Tags": [
                                        {{"Key": "Project", "Value": "SolidaryTech"}},
                                        {{"Key": "Name", "Value": "solidarytech-aws-pg-replica"}},
                                        {{"Key": "Role", "Value": "PostgreSQL-15-Logical-Replica"}},
                                    ],
                                }}]
                            }}]
                        }}))
                elif op == "start-instances":
                    state["ec2_state"] = "running"
                    record_event(state, "aws:ec2-start-postgres")
                    save_state(state)
                elif op == "authorize-security-group-ingress":
                    cidr = get_opt("--cidr")
                    sg = get_opt("--source-group")
                    rule = f"cidr:{{cidr}}" if cidr else f"sg:{{sg}}"
                    if rule in state["sg_rules"]:
                        print("InvalidPermission.Duplicate", file=sys.stderr)
                        sys.exit(254)
                    state["sg_rules"].append(rule)
                    record_event(state, f"aws:sg-authorize:{{rule}}")
                    save_state(state)
                elif op == "wait":
                    pass
                sys.exit(0)

            if svc == "dynamodb":
                if op == "describe-table":
                    if not state["dynamodb_exists"]:
                        print("An error occurred (ResourceNotFoundException)", file=sys.stderr)
                        sys.exit(254)
                    tbl = {{
                        "Table": {{
                            "TableName": "solidarytech-volunteers",
                            "TableStatus": "ACTIVE",
                            "TableArn": "arn:aws:dynamodb:us-east-1:123456789012:table/solidarytech-volunteers",
                            "KeySchema": [{{"AttributeName": "id", "KeyType": "HASH"}}],
                            "AttributeDefinitions": [{{"AttributeName": "id", "AttributeType": "S"}}],
                        }}
                    }}
                    if state["dynamodb_billing"] == "PAY_PER_REQUEST":
                        tbl["Table"]["BillingModeSummary"] = {{"BillingMode": "PAY_PER_REQUEST"}}
                    print(json.dumps(tbl))
                elif op == "create-table":
                    state["dynamodb_exists"] = True
                    state["dynamodb_billing"] = "PAY_PER_REQUEST"
                    record_event(state, "aws:dynamodb-create")
                    save_state(state)
                elif op == "update-table":
                    state["dynamodb_billing"] = "PAY_PER_REQUEST"
                    record_event(state, "aws:dynamodb-migrate-billing")
                    save_state(state)
                elif op == "list-tags-of-resource":
                    print(json.dumps({{"Tags": state["dynamodb_tags"]}}))
                elif op == "tag-resource":
                    state["dynamodb_tags"] = [
                        {{"Key": "Project", "Value": "SolidaryTech"}},
                        {{"Key": "Environment", "Value": "Production"}},
                        {{"Key": "CostCenter", "Value": "NGO-Core"}},
                    ]
                    record_event(state, "aws:dynamodb-tag")
                    save_state(state)
                elif op == "wait":
                    pass
                sys.exit(0)

            if svc == "ssm":
                if op == "describe-instance-information":
                    print("Online")
                elif op == "send-command":
                    params_ref = get_opt("--parameters")
                    payload = json.loads(Path(params_ref.replace("file://", "")).read_text(encoding="utf-8"))
                    script = payload["commands"][0]
                    if "openssl genpkey" in script:
                        key_dir = Path(state["ssm_key_dir"])
                        key_dir.mkdir(parents=True, exist_ok=True)
                        subprocess.run(["openssl", "genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048", "-out", str(key_dir / "priv.pem")], check=True, capture_output=True)
                        subprocess.run(["openssl", "pkey", "-in", str(key_dir / "priv.pem"), "-pubout", "-out", str(key_dir / "pub.pem")], check=True, capture_output=True)
                        print("cmd-bootstrap-1111")
                        record_event(state, "aws:ssm-bootstrap-key")
                    else:
                        # Decifra o verifier real gerado por generate-postgres-scram-verifier.py e valida formato SCRAM!
                        match = re.search(r"printf '%s' '?([A-Za-z0-9+/=]+)'? \\| base64 --decode", script)
                        assert match, "Ciphertext SCRAM nao encontrado no comando SSM"
                        enc_bytes = base64.b64decode(match.group(1))
                        key_dir = Path(state["ssm_key_dir"])
                        dec = subprocess.run(
                            ["openssl", "pkeyutl", "-decrypt", "-inkey", str(key_dir / "priv.pem"), "-pkeyopt", "rsa_padding_mode:oaep", "-pkeyopt", "rsa_oaep_md:sha256"],
                            input=enc_bytes,
                            check=True,
                            capture_output=True,
                        ).stdout.decode("ascii")
                        assert re.fullmatch(r"SCRAM-SHA-256\\$4096:[A-Za-z0-9+/]+={{0,2}}\\$[A-Za-z0-9+/]+={{0,2}}:[A-Za-z0-9+/]+={{0,2}}", dec), f"Verifier invalido: {{dec}}"
                        print("cmd-apply-2222")
                        record_event(state, "aws:ssm-scram-sync")
                    save_state(state)
                elif op == "get-command-invocation":
                    q = get_opt("--query")
                    if q == "Status":
                        print("Success")
                    elif q == "StandardOutputContent":
                        print((Path(state["ssm_key_dir"]) / "pub.pem").read_text(encoding="utf-8"))
                    else:
                        print("")
                elif op == "wait":
                    pass
                sys.exit(0)

            sys.exit(0)
            """
        ),
    )

    # Mock helm
    _write_executable(
        mock_bin / "helm",
        textwrap.dedent(
            f"""\
            #!/usr/bin/env python3
            import sys
            sys.path.insert(0, {str(mock_bin)!r})
            from _mock_state import load_state, save_state, record_event
            args = sys.argv[1:]
            if args and args[0] == "upgrade":
                state = load_state()
                record_event(state, f"helm:{{args[2]}}")
                if args[2] == "argocd":
                    state["namespaces"]["argocd"] = True
                    state["secrets"]["argocd/argocd-secret"] = {{"data": {{}}}}
                save_state(state)
            """
        ),
    )

    # Mock kustomize (renderiza manifestos reais do overlay aws-primary!)
    _write_executable(
        mock_bin / "kustomize",
        textwrap.dedent(
            f"""\
            #!/usr/bin/env python3
            import sys
            from pathlib import Path
            import yaml

            root = Path({str(REPO_ROOT)!r})
            docs = []
            for rel in (
                "k8s/base/namespace.yaml",
                "k8s/overlays/aws-primary/configmap.yaml",
                "k8s/base/ngo-service/deployment.yaml",
                "k8s/base/donation-service/deployment.yaml",
                "k8s/base/volunteer-service/deployment.yaml",
                "k8s/overlays/aws-primary/otel-collector.yaml",
            ):
                for d in yaml.safe_load_all((root / rel).read_text(encoding="utf-8")):
                    if isinstance(d, dict):
                        if d.get("kind") != "Namespace" and d.get("kind") not in ("ClusterRole", "ClusterRoleBinding"):
                            d.setdefault("metadata", {{}})["namespace"] = "solidarytech"
                        docs.append(d)
            print(yaml.safe_dump_all(docs))
            """
        ),
    )

    # Mock oci CLI
    _write_executable(
        mock_bin / "oci",
        textwrap.dedent(
            f"""\
            #!/usr/bin/env python3
            import base64
            import json
            import sys

            sys.path.insert(0, {str(mock_bin)!r})
            from _mock_state import load_state, save_state, record_event

            args = sys.argv[1:]
            state = load_state()
            joined = " ".join(args)

            def get_opt(flag, default=""):
                if flag in args:
                    idx = args.index(flag)
                    if idx + 1 < len(args):
                        return args[idx + 1]
                return default

            if "os ns get" in joined:
                print("mocknamespace")
            elif "kms management vault list" in joined:
                if "--raw-output" in args:
                    print("ocid1.vault.oc1..mock")
                else:
                    print(json.dumps([{{"id": "ocid1.vault.oc1..mock", "display-name": "solidarytech-vault-prod", "lifecycle-state": "ACTIVE"}}]))
            elif "kms management vault get" in joined:
                print(json.dumps({{"id": "ocid1.vault.oc1..mock", "lifecycle-state": "ACTIVE"}}))
            elif "ce cluster get" in joined:
                print(json.dumps({{"id": "ocid1.cluster.oc1..mock", "lifecycle-state": "ACTIVE", "compartment-id": "ocid1.compartment.oc1..mock"}}))
            elif "ce cluster create-kubeconfig" in joined:
                from pathlib import Path
                kc = Path(get_opt("--file"))
                kc.parent.mkdir(parents=True, exist_ok=True)
                kc.write_text("apiVersion: v1\\nkind: Config\\n", encoding="utf-8")
                record_event(state, "oci:create-kubeconfig")
                save_state(state)
            elif "secrets secret-bundle get-secret-bundle-by-name" in joined:
                sec_name = get_opt("--secret-name")
                secrets_map = {{
                    "solidarytech-postgres-password": state["expected_pg_password"],
                    "solidarytech-argocd-admin-password": {FAKE_ARGOCD_PW!r},
                    "solidarytech-grafana-admin-password": {FAKE_GRAFANA_PW!r},
                }}
                val = secrets_map.get(sec_name, "mock-value")
                print(base64.b64encode(val.encode("utf-8")).decode("ascii"))
            elif "vault secret list" in joined:
                print("[]")
            elif "network security-list list" in joined:
                print("ocid1.securitylist.oc1..mock")
            elif "network security-list get" in joined:
                print(json.dumps({{"etag": "etag-1", "data": {{"ingress-security-rules": state["oci_sl_rules"]}}}}))
            elif "network security-list update" in joined:
                from pathlib import Path
                upd = get_opt("--ingress-security-rules").replace("file://", "")
                state["oci_sl_rules"] = json.loads(Path(upd).read_text(encoding="utf-8"))
                record_event(state, f"oci:sl-update:{{len(state['oci_sl_rules'])}}")
                save_state(state)
            """
        ),
    )

    # Mock terraform
    _write_executable(
        mock_bin / "terraform",
        textwrap.dedent(
            """\
            #!/usr/bin/env python3
            import json
            import sys

            joined = " ".join(sys.argv[1:])
            if "output -json" in joined:
                if "oci-k8s" in joined:
                    print(json.dumps({"oke_cluster_id": {"value": "ocid1.cluster.oc1..mock"}}))
                else:
                    print(json.dumps({
                        "postgres_private_ip": {"value": "10.0.20.15"},
                        "postgres_admin_username": {"value": "solidaryadmin"},
                    }))
            """
        ),
    )

    # Mock curl (para descoberta do IP publico do runner no OKE)
    _write_executable(
        mock_bin / "curl",
        "#!/usr/bin/env bash\necho '198.51.100.42'\n",
    )


def _apply_env_file(env: dict, kv_file: Path) -> None:
    if not kv_file.exists():
        return
    for line in kv_file.read_text(encoding="utf-8").splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            env[k] = v


def _read_outputs(out_file: Path) -> dict:
    res = {}
    if not out_file.exists():
        return res
    for line in out_file.read_text(encoding="utf-8").splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            res[k] = v
    return res


def _run_workflow_simulation(
    workflow_path: Path,
    *,
    scenario: str,
    skip_step_ids: set[str],
    initial_state: dict,
    secret_env_map: dict[str, str],
) -> tuple[dict, str, str, Path, Path]:
    wf = yaml.safe_load(workflow_path.read_text(encoding="utf-8"))
    job = wf["jobs"]["bootstrap"]

    tmp_root = Path(tempfile.mkdtemp(prefix=f"sim-{scenario}-"))
    mock_bin = tmp_root / "mock-bin"
    mock_bin.mkdir()
    mock_pylib = tmp_root / "mock-pylib"
    mock_pylib.mkdir()
    (mock_pylib / "bcrypt.py").write_text(
        textwrap.dedent(
            """\
            import hashlib

            def gensalt():
                return b"$2b$12$mockmocksalt0000000000"

            def hashpw(pw: bytes, salt: bytes) -> bytes:
                digest = hashlib.sha256(salt + pw).hexdigest()[:31].encode("ascii")
                return salt + digest

            def checkpw(pw: bytes, hashed: bytes) -> bool:
                return hashpw(pw, hashed[:29]) == hashed
            """
        ),
        encoding="utf-8",
    )
    runner_temp = tmp_root / "runner-temp"
    runner_temp.mkdir()
    fake_home = tmp_root / "home"
    fake_home.mkdir()
    state_file = tmp_root / "state.json"
    initial_state["ssm_key_dir"] = str(tmp_root / "ssm-keys")
    state_file.write_text(json.dumps(initial_state), encoding="utf-8")
    _create_mock_binaries(mock_bin, state_file)

    github_env_file = tmp_root / "github_env"
    github_summary_file = tmp_root / "github_summary"
    github_env_file.write_text("", encoding="utf-8")
    github_summary_file.write_text("", encoding="utf-8")

    env = os.environ.copy()
    existing_py = env.get("PYTHONPATH", "")
    env.update(
        {
            "PATH": f"{mock_bin}:{os.environ.get('PATH', '')}",
            "PYTHONPATH": f"{mock_pylib}:{existing_py}" if existing_py else str(mock_pylib),
            "HOME": str(fake_home),
            "RUNNER_TEMP": str(runner_temp),
            "GITHUB_ENV": str(github_env_file),
            "GITHUB_STEP_SUMMARY": str(github_summary_file),
            "GITHUB_RUN_ID": "99999",
            "GITHUB_RUN_ATTEMPT": "1",
            "GITHUB_ACTIONS": "true",
            "MOCK_STATE_FILE": str(state_file),
        }
    )
    for k, v in (job.get("env") or {}).items():
        val = str(v)
        if "${{" in val:
            if "github.repository_owner" in val:
                val = "usercristian"
            elif "secrets.OCI_USER_OCID" in val:
                val = secret_env_map.get("OCI_USER_OCID", "")
            elif "secrets.OCI_COMPARTMENT_OCID" in val:
                val = secret_env_map.get("OCI_COMPARTMENT_OCID", "")
        env[k] = val

    step_outputs: dict[str, dict[str, str]] = {}
    step_outcomes: dict[str, str] = {}
    all_logs: list[str] = []

    for step in job.get("steps") or []:
        if "run" not in step:
            continue
        step_id = step.get("id") or step.get("name", "unnamed")
        if step_id in skip_step_ids or step.get("name") in skip_step_ids:
            continue

        _apply_env_file(env, github_env_file)
        step_env = env.copy()
        out_file = tmp_root / f"out_{re.sub(r'[^a-zA-Z0-9_]', '_', step_id)}"
        out_file.write_text("", encoding="utf-8")
        step_env["GITHUB_OUTPUT"] = str(out_file)

        for k, raw_val in (step.get("env") or {}).items():
            val = str(raw_val)
            m_secret = re.fullmatch(r"\$\{\{\s*secrets\.([A-Z0-9_]+)\s*\}\}", val)
            if m_secret:
                step_env[k] = secret_env_map.get(m_secret.group(1), "")
            elif "github.workspace" in val:
                step_env[k] = val.replace("${{ github.workspace }}", str(REPO_ROOT))
            elif "github.repository_owner" in val:
                step_env[k] = "usercristian"
            elif "job.status" in val:
                step_env[k] = "success"
            elif "steps." in val:
                # Resolve expressoes simples steps.<id>.outputs.<key> / .outcome
                resolved = ""
                for expr in val.replace("${{", "").replace("}}", "").split("||"):
                    expr = expr.strip()
                    m_out = re.fullmatch(r"steps\.([a-z0-9_-]+)\.outputs\.([a-z0-9_]+)", expr)
                    m_oc = re.fullmatch(r"steps\.([a-z0-9_-]+)\.outcome", expr)
                    if m_out:
                        resolved = step_outputs.get(m_out.group(1), {}).get(m_out.group(2), "")
                    elif m_oc:
                        resolved = step_outcomes.get(m_oc.group(1), "skipped")
                    if resolved:
                        break
                step_env[k] = resolved
            else:
                step_env[k] = val

        proc = subprocess.run(
            ["bash", "-e", "-c", step["run"]],
            cwd=str(REPO_ROOT),
            env=step_env,
            capture_output=True,
            text=True,
            check=False,
        )
        all_logs.append(f"--- STEP {step_id} ---\n{proc.stdout}\n{proc.stderr}")
        if proc.returncode != 0:
            raise AssertionError(
                f"Step '{step_id}' ({step.get('name')}) falhou em {workflow_path.name} "
                f"({scenario}) com rc={proc.returncode}.\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
            )
        step_outcomes[step_id] = "success"
        step_outputs[step_id] = _read_outputs(out_file)

    final_state = json.loads(state_file.read_text(encoding="utf-8"))
    summary_text = github_summary_file.read_text(encoding="utf-8")
    return final_state, "\n".join(all_logs), summary_text, runner_temp, fake_home


class BootstrapEndToEndSimulationTests(unittest.TestCase):
    def _aws_secrets(self) -> dict[str, str]:
        ini = (
            "[default]\n"
            f"aws_access_key_id={FAKE_AWS_KEY_ID}\n"
            f"aws_secret_access_key={FAKE_AWS_SECRET}\n"
            f"aws_session_token={FAKE_AWS_SESSION}\n"
        )
        return {
            "AWS_CREDENTIALS": ini,
            "POSTGRES_PASSWORD": SPECIAL_PG_PASSWORD,
            "AWS_POSTGRES_PASSWORD": "",
            "GHCR_READ_TOKEN": FAKE_GHCR_TOKEN,
            "GITHUB_TOKEN": "ghs_fallback",
            "DD_API_KEY": FAKE_DD_API_KEY,
            "OCI_TENANCY_OCID": "ocid1.tenancy.oc1..mock",
            "OCI_USER_OCID": "ocid1.user.oc1..mock",
            "OCI_FINGERPRINT": "aa:bb:cc:dd",
            "OCI_PRIVATE_KEY": FAKE_OCI_PRIVATE_KEY,
            "OCI_COMPARTMENT_OCID": "ocid1.compartment.oc1..mock",
        }

    def _assert_no_secret_leaks(self, logs: str, summary: str) -> None:
        # Remove linhas oficiais ::add-mask:: (que o GitHub Actions oculta automaticamente)
        visible_logs = "\n".join(
            line for line in logs.splitlines() if not line.startswith("::add-mask::")
        )
        combined = visible_logs + "\n" + summary
        for secret in (
            SPECIAL_PG_PASSWORD,
            quote(SPECIAL_PG_PASSWORD, safe=""),
            FAKE_AWS_KEY_ID,
            FAKE_AWS_SECRET,
            FAKE_AWS_SESSION,
            FAKE_GHCR_TOKEN,
            FAKE_DD_API_KEY,
            FAKE_OCI_KEY_BODY,
            FAKE_ARGOCD_PW,
            FAKE_GRAFANA_PW,
            "postgresql://",
        ):
            self.assertNotIn(secret, combined, f"Segredo/URI vazado nos logs ou summary: {secret[:8]}...")

    def test_aws_eks_bootstrap_cold_start_and_rerun(self):
        for scenario, ec2_state, ddb_exists, ddb_billing, existing_ns in (
            ("cold-start", "stopped", False, "PROVISIONED", False),
            ("rerun", "running", True, "PAY_PER_REQUEST", True),
        ):
            with self.subTest(scenario=scenario):
                initial_state = {
                    "expected_pg_host": "10.20.1.143",
                    "expected_pg_password": SPECIAL_PG_PASSWORD,
                    "ec2_state": ec2_state,
                    "dynamodb_exists": ddb_exists,
                    "dynamodb_billing": ddb_billing,
                    "dynamodb_tags": [] if not existing_ns else [
                        {"Key": "Project", "Value": "SolidaryTech"},
                        {"Key": "Environment", "Value": "Production"},
                        {"Key": "CostCenter", "Value": "NGO-Core"},
                    ],
                    "sg_rules": [],
                    "namespaces": {"solidarytech": True} if existing_ns else {},
                    "secrets": {},
                    "configmaps": {},
                    "pods": {},
                    "deployments": {},
                    "applications": {},
                    "oci_sl_rules": [],
                    "events": [],
                }
                state, logs, summary, runner_temp, fake_home = _run_workflow_simulation(
                    AWS_WORKFLOW,
                    scenario=f"aws-{scenario}",
                    skip_step_ids={"Instalar Kustomize", "validate-ghcr"},
                    initial_state=initial_state,
                    secret_env_map=self._aws_secrets(),
                )
                self._assert_no_secret_leaks(logs, summary)

                # Verifica montagem e round-trip de NGO_DATABASE_URL e DONATION_DATABASE_URL
                db_secret = state["secrets"]["solidarytech/solidarytech-db-secret"]["data"]
                for key, db_path in (("NGO_DATABASE_URL", "/ngos"), ("DONATION_DATABASE_URL", "/donations")):
                    uri = base64.b64decode(db_secret[key]).decode("utf-8")
                    parts = urlsplit(uri)
                    self.assertEqual(parts.hostname, "10.20.1.143")
                    self.assertEqual(parts.path, db_path)
                    self.assertEqual(unquote(parts.password or ""), SPECIAL_PG_PASSWORD)
                    params = dict(parse_qsl(parts.query))
                    self.assertEqual(params["sslmode"], "require")
                    self.assertEqual(params["connect_timeout"], "10")

                # Verifica ordem estrita: Secrets -> probe -> deployments -> rollout restart
                events = state["events"]
                idx_db_secret = events.index("k8s:secret:solidarytech/solidarytech-db-secret")
                idx_aws_secret = events.index("k8s:secret:solidarytech/solidarytech-aws-credentials")
                idx_probe_auth = events.index("probe:dsn-auth")
                idx_deploy_ngo = events.index("k8s:deployment:solidarytech/ngo-service")
                idx_restart_ngo = events.index("k8s:rollout-restart:solidarytech/deployment/ngo-service")
                idx_restart_vol = events.index("k8s:rollout-restart:solidarytech/deployment/volunteer-service")
                self.assertLess(idx_db_secret, idx_probe_auth)
                self.assertLess(idx_aws_secret, idx_probe_auth)
                self.assertLess(idx_probe_auth, idx_deploy_ngo)
                self.assertLess(idx_deploy_ngo, idx_restart_ngo)
                self.assertLess(idx_deploy_ngo, idx_restart_vol)

                # Verifica que autorizacao SG dos worker nodes e SSM SCRAM ocorreram
                self.assertIn("aws:ssm-scram-sync", events)
                self.assertIn("sg:sg-0a1b2c3d4e5f0001", state["sg_rules"])
                self.assertIn("sg:sg-0a1b2c3d4e5f0003", state["sg_rules"])
                self.assertIn("sg:sg-0a1b2c3d4e5f0002", state["sg_rules"])

                # Verifica limpeza garantida no Estagio 5
                self.assertFalse((runner_temp / "aws-credentials").exists())
                self.assertFalse((runner_temp / "solidarytech-pg-pass.tmp").exists())
                self.assertFalse((fake_home / ".kube/config").exists())

    def test_oci_oke_bootstrap_cold_start_and_rerun(self):
        for scenario, ddb_billing, existing_ns in (
            ("cold-start", "PROVISIONED", False),
            ("rerun", "PAY_PER_REQUEST", True),
        ):
            with self.subTest(scenario=scenario):
                initial_state = {
                    "expected_pg_host": "10.0.20.15",
                    "expected_pg_password": SPECIAL_PG_PASSWORD,
                    "ec2_state": "running",
                    "dynamodb_exists": True,
                    "dynamodb_billing": ddb_billing,
                    "dynamodb_tags": [] if not existing_ns else [
                        {"Key": "Project", "Value": "SolidaryTech"},
                        {"Key": "Environment", "Value": "Production"},
                        {"Key": "CostCenter", "Value": "NGO-Core"},
                    ],
                    "sg_rules": [],
                    "namespaces": {"solidarytech": True, "observability": True} if existing_ns else {},
                    "secrets": {},
                    "configmaps": {},
                    "pods": {},
                    "deployments": {},
                    "applications": {},
                    "oci_sl_rules": [],
                    "events": [],
                }
                state, logs, summary, runner_temp, fake_home = _run_workflow_simulation(
                    OCI_WORKFLOW,
                    scenario=f"oci-{scenario}",
                    skip_step_ids={"install-oci-cli", "vault-preflight", "validate-ghcr"},
                    initial_state=initial_state,
                    secret_env_map=self._aws_secrets(),
                )
                self._assert_no_secret_leaks(logs, summary)

                # Verifica Secrets e URL-encoding no OKE
                db_secret = state["secrets"]["solidarytech/solidarytech-db-secret"]["data"]
                for key, db_path in (("NGO_DATABASE_URL", "/ngos"), ("DONATION_DATABASE_URL", "/donations")):
                    uri = base64.b64decode(db_secret[key]).decode("utf-8")
                    parts = urlsplit(uri)
                    self.assertEqual(parts.hostname, "10.0.20.15")
                    self.assertEqual(parts.path, db_path)
                    self.assertEqual(unquote(parts.password or ""), SPECIAL_PG_PASSWORD)
                    params = dict(parse_qsl(parts.query))
                    self.assertEqual(params["sslmode"], "require")
                    self.assertEqual(params["connect_timeout"], "10")

                # Verifica ordem estrita no OKE: Secrets (DB + AWS) -> probe -> Application ArgoCD -> rollout restart dos 3 servicos
                events = state["events"]
                idx_db_sec = events.index("k8s:secret:solidarytech/solidarytech-db-secret")
                idx_aws_sec = events.index("k8s:secret:solidarytech/solidarytech-aws-credentials")
                idx_probe = events.index("probe:postgres-auth")
                idx_argo_app = events.index("k8s:application:argocd/solidarytech-oci-prod")
                idx_restart_ngo = events.index("k8s:rollout-restart:solidarytech/deployment/ngo-service")
                idx_restart_don = events.index("k8s:rollout-restart:solidarytech/deployment/donation-service")
                idx_restart_vol = events.index("k8s:rollout-restart:solidarytech/deployment/volunteer-service")
                self.assertLess(idx_db_sec, idx_probe)
                self.assertLess(idx_aws_sec, idx_probe)
                self.assertLess(idx_probe, idx_argo_app)
                self.assertLess(idx_argo_app, idx_restart_ngo)
                self.assertLess(idx_argo_app, idx_restart_don)
                self.assertLess(idx_argo_app, idx_restart_vol)

                # Regra temporaria TCP/6443 revogada e credenciais locais removidas
                self.assertEqual(state["oci_sl_rules"], [])
                self.assertFalse((runner_temp / "aws-credentials").exists())
                self.assertFalse((fake_home / ".kube/config").exists())
                self.assertFalse((fake_home / ".oci/oci_api_key.pem").exists())


if __name__ == "__main__":
    unittest.main()
