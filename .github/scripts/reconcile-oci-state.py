#!/usr/bin/env python3
"""Reconcilia recursos OCI ja existentes fora do terraform.tfstate via terraform import.

Responsabilidades separadas em camadas:
- Sanitizacao e registro de logs sem exposicao de OCIDs, tokens ou segredos.
- Mapeamento declarativo dos recursos gerenciados por ambiente (oci-data, oci-k8s).
- Leitura segura do state atual via Terraform CLI.
- Consulta somente leitura via OCI CLI com retentativa para falhas transitorias.
- Execucao controlada de terraform import apenas para recursos unicos e em estado valido.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass, field
from typing import Callable

OCID_PATTERN = re.compile(r"ocid1\.[A-Za-z0-9._-]+")
SECRET_PATTERN = re.compile(
    r"(?i)(token|secret|password|private[_-]?key|authorization)\s*[:=]\s*\S+"
)

BLOCKED_LIFECYCLE_STATES = frozenset(
    {
        "DELETING",
        "DELETED",
        "TERMINATING",
        "TERMINATED",
        "FAILED",
        "INACTIVE",
    }
)

TRANSIENT_ERROR_MARKERS = (
    "TooManyRequests",
    "429",
    "InternalError",
    "ServiceUnavailable",
    "500",
    "502",
    "503",
    "504",
    "RequestException",
    "ConnectionError",
    "ReadTimeout",
    "timed out",
)

NON_TRANSIENT_AUTH_MARKERS = (
    "NotAuthorizedOrNotFound",
    "NotAuthenticated",
    "401",
    "403",
    "InvalidParameter",
)


@dataclass(frozen=True)
class ResourceSpec:
    address: str
    service_args: tuple[str, ...]
    name_field: str
    match_name: str
    scope: str  # "tenancy" | "compartment"
    data_path: tuple[str, ...] = ("data",)
    state_field: str = "lifecycle-state"
    allowed_states: frozenset[str] = field(default_factory=lambda: frozenset({"ACTIVE"}))
    parent_key: str | None = None  # "vcn_id" | "cluster_id"
    parent_cli_flag: str | None = None
    provides_key: str | None = None  # "vcn_id" | "cluster_id"
    match_name_env_resolver: Callable[[dict[str, str]], str | None] | None = None
    subnet_vcn_guard: bool = False
    vcn_match_guard: bool = False


def redact_sensitive(text: str) -> str:
    if not text:
        return ""
    sanitized = OCID_PATTERN.sub("<REDACTED_OCID>", text)
    sanitized = SECRET_PATTERN.sub(lambda m: f"{m.group(1)}=<REDACTED>", sanitized)
    return sanitized


def log_status(address: str, status: str, detail: str = "") -> None:
    safe_detail = redact_sensitive(detail).replace("\n", " ").strip()
    if safe_detail:
        print(f"[reconcile] {address}: {status} ({safe_detail})")
    else:
        print(f"[reconcile] {address}: {status}")


def resolve_oke_node_pool_name(env: dict[str, str]) -> str | None:
    shape = env.get("TF_VAR_worker_shape", "").strip()
    if not shape:
        return None
    if shape in {"VM.Standard.A1.Flex", "VM.Standard.A2.Flex"}:
        return "solidarytech-aarch64-pool"
    return "solidarytech-x86_64-pool"


def build_specs(target: str) -> list[ResourceSpec]:
    if target == "oci-data":
        return [
            ResourceSpec(
                address="oci_identity_policy.oke_service_policy",
                service_args=("iam", "policy", "list"),
                name_field="name",
                match_name="solidarytech-oke-service-policy",
                scope="tenancy",
                allowed_states=frozenset({"ACTIVE"}),
            ),
            ResourceSpec(
                address="module.network.oci_core_vcn.main",
                service_args=("network", "vcn", "list"),
                name_field="display-name",
                match_name="solidarytech-vcn",
                scope="compartment",
                allowed_states=frozenset({"AVAILABLE"}),
                provides_key="vcn_id",
            ),
            ResourceSpec(
                address="module.network.oci_core_internet_gateway.igw",
                service_args=("network", "internet-gateway", "list"),
                name_field="display-name",
                match_name="solidarytech-igw",
                scope="compartment",
                allowed_states=frozenset({"AVAILABLE"}),
                parent_key="vcn_id",
                parent_cli_flag="--vcn-id",
            ),
            ResourceSpec(
                address="module.network.oci_core_nat_gateway.nat",
                service_args=("network", "nat-gateway", "list"),
                name_field="display-name",
                match_name="solidarytech-nat",
                scope="compartment",
                allowed_states=frozenset({"AVAILABLE"}),
                parent_key="vcn_id",
                parent_cli_flag="--vcn-id",
            ),
            ResourceSpec(
                address="module.network.oci_core_service_gateway.sgw",
                service_args=("network", "service-gateway", "list"),
                name_field="display-name",
                match_name="solidarytech-sgw",
                scope="compartment",
                allowed_states=frozenset({"AVAILABLE"}),
                parent_key="vcn_id",
                parent_cli_flag="--vcn-id",
            ),
            ResourceSpec(
                address="module.network.oci_core_route_table.public",
                service_args=("network", "route-table", "list"),
                name_field="display-name",
                match_name="solidarytech-rt-public",
                scope="compartment",
                allowed_states=frozenset({"AVAILABLE"}),
                parent_key="vcn_id",
                parent_cli_flag="--vcn-id",
            ),
            ResourceSpec(
                address="module.network.oci_core_route_table.private",
                service_args=("network", "route-table", "list"),
                name_field="display-name",
                match_name="solidarytech-rt-private",
                scope="compartment",
                allowed_states=frozenset({"AVAILABLE"}),
                parent_key="vcn_id",
                parent_cli_flag="--vcn-id",
            ),
            ResourceSpec(
                address="module.network.oci_core_security_list.public_lb",
                service_args=("network", "security-list", "list"),
                name_field="display-name",
                match_name="solidarytech-sl-public-lb",
                scope="compartment",
                allowed_states=frozenset({"AVAILABLE"}),
                parent_key="vcn_id",
                parent_cli_flag="--vcn-id",
            ),
            ResourceSpec(
                address="module.network.oci_core_security_list.private_oke",
                service_args=("network", "security-list", "list"),
                name_field="display-name",
                match_name="solidarytech-sl-private-oke",
                scope="compartment",
                allowed_states=frozenset({"AVAILABLE"}),
                parent_key="vcn_id",
                parent_cli_flag="--vcn-id",
            ),
            ResourceSpec(
                address="module.network.oci_core_security_list.private_db",
                service_args=("network", "security-list", "list"),
                name_field="display-name",
                match_name="solidarytech-sl-private-db",
                scope="compartment",
                allowed_states=frozenset({"AVAILABLE"}),
                parent_key="vcn_id",
                parent_cli_flag="--vcn-id",
            ),
            ResourceSpec(
                address="module.network.oci_core_subnet.public_lb",
                service_args=("network", "subnet", "list"),
                name_field="display-name",
                match_name="solidarytech-subnet-public-lb",
                scope="compartment",
                allowed_states=frozenset({"AVAILABLE"}),
                parent_key="vcn_id",
                parent_cli_flag="--vcn-id",
            ),
            ResourceSpec(
                address="module.network.oci_core_subnet.private_oke",
                service_args=("network", "subnet", "list"),
                name_field="display-name",
                match_name="solidarytech-subnet-private-oke",
                scope="compartment",
                allowed_states=frozenset({"AVAILABLE"}),
                parent_key="vcn_id",
                parent_cli_flag="--vcn-id",
            ),
            ResourceSpec(
                address="module.network.oci_core_subnet.private_db",
                service_args=("network", "subnet", "list"),
                name_field="display-name",
                match_name="solidarytech-subnet-private-db",
                scope="compartment",
                allowed_states=frozenset({"AVAILABLE"}),
                parent_key="vcn_id",
                parent_cli_flag="--vcn-id",
            ),
            ResourceSpec(
                address="module.postgres.oci_psql_db_system.main",
                service_args=("psql", "db-system-collection", "list-db-systems"),
                name_field="display-name",
                match_name="solidarytech-postgres-prod",
                scope="compartment",
                data_path=("data", "items"),
                allowed_states=frozenset({"ACTIVE"}),
                subnet_vcn_guard=True,
            ),
        ]

    if target == "oci-k8s":
        return [
            ResourceSpec(
                address="module.oke.oci_containerengine_cluster.main",
                service_args=("ce", "cluster", "list"),
                name_field="name",
                match_name="solidarytech-oke-cluster",
                scope="compartment",
                allowed_states=frozenset({"ACTIVE"}),
                provides_key="cluster_id",
                vcn_match_guard=True,
            ),
            ResourceSpec(
                address="module.oke.oci_containerengine_node_pool.arm64_pool",
                service_args=("ce", "node-pool", "list"),
                name_field="name",
                match_name="",
                scope="compartment",
                allowed_states=frozenset({"ACTIVE"}),
                parent_key="cluster_id",
                parent_cli_flag="--cluster-id",
                match_name_env_resolver=resolve_oke_node_pool_name,
            ),
        ]

    raise ValueError(f"Ambiente alvo nao suportado: {target}")


class TerraformClient:
    def __init__(self, working_dir: str, timeout_seconds: int = 180) -> None:
        self.working_dir = working_dir
        self.timeout_seconds = timeout_seconds

    def list_state_addresses(self) -> set[str]:
        proc = subprocess.run(
            ["terraform", "state", "list"],
            cwd=self.working_dir,
            capture_output=True,
            text=True,
            timeout=self.timeout_seconds,
        )
        if proc.returncode != 0:
            err = redact_sensitive(proc.stderr or proc.stdout).strip()
            if "No state file was found" in err or "state snapshot" in err:
                return set()
            raise RuntimeError(f"Falha ao executar terraform state list: {err}")
        return {line.strip() for line in proc.stdout.splitlines() if line.strip()}

    def read_resource_id(self, address: str) -> str | None:
        proc = subprocess.run(
            ["terraform", "state", "show", "-no-color", address],
            cwd=self.working_dir,
            capture_output=True,
            text=True,
            timeout=self.timeout_seconds,
        )
        if proc.returncode != 0:
            return None
        match = re.search(r'^\s*id\s*=\s*"([^"]+)"', proc.stdout, flags=re.MULTILINE)
        return match.group(1) if match else None

    def import_resource(self, address: str, resource_id: str) -> tuple[bool, str]:
        proc = subprocess.run(
            ["terraform", "import", "-input=false", "-no-color", address, resource_id],
            cwd=self.working_dir,
            capture_output=True,
            text=True,
            timeout=self.timeout_seconds,
        )
        if proc.returncode == 0:
            return True, ""
        combined = f"{proc.stderr}\n{proc.stdout}"
        return False, redact_sensitive(combined).strip()


class OciClient:
    def __init__(self, region: str, auth_mode: str = "api_key", retries: int = 3) -> None:
        self.region = region
        self.auth_mode = auth_mode
        self.retries = retries

    def run_json(self, args: list[str], timeout_seconds: int = 60) -> dict | list | None:
        cmd = ["oci", "--auth", self.auth_mode, "--region", self.region] + args
        last_err = ""
        for attempt in range(1, self.retries + 1):
            try:
                proc = subprocess.run(
                    cmd,
                    capture_output=True,
                    text=True,
                    timeout=timeout_seconds,
                )
            except subprocess.TimeoutExpired:
                last_err = "timeout ao consultar OCI CLI"
                if attempt < self.retries:
                    time.sleep(attempt * 2)
                    continue
                raise RuntimeError(last_err) from None

            if proc.returncode == 0:
                if not proc.stdout.strip():
                    return {}
                return json.loads(proc.stdout)

            raw_err = redact_sensitive((proc.stderr or proc.stdout).strip())
            last_err = raw_err[:300]
            if any(marker in raw_err for marker in NON_TRANSIENT_AUTH_MARKERS):
                raise PermissionError(last_err)
            if any(marker in raw_err for marker in TRANSIENT_ERROR_MARKERS) and attempt < self.retries:
                time.sleep(attempt * 2)
                continue
            raise RuntimeError(last_err)

        raise RuntimeError(last_err)

    def extract_items(self, payload: dict | list | None, data_path: tuple[str, ...]) -> list[dict]:
        current = payload
        for key in data_path:
            if not isinstance(current, dict):
                return []
            current = current.get(key)
        if isinstance(current, list):
            return [item for item in current if isinstance(item, dict)]
        return []

    def get_db_system_subnet_id(self, db_system_id: str) -> str | None:
        payload = self.run_json(["psql", "db-system", "get", "--db-system-id", db_system_id])
        if not isinstance(payload, dict):
            return None
        net = payload.get("data", {}).get("network-details", {})
        return net.get("subnet-id") if isinstance(net, dict) else None

    def get_subnet_vcn_id(self, subnet_id: str) -> str | None:
        payload = self.run_json(["network", "subnet", "get", "--subnet-id", subnet_id])
        if not isinstance(payload, dict):
            return None
        data = payload.get("data", {})
        return data.get("vcn-id") if isinstance(data, dict) else None


def resolve_scope_id(spec: ResourceSpec, tenancy_ocid: str, compartment_ocid: str) -> str:
    return tenancy_ocid if spec.scope == "tenancy" else compartment_ocid


def filter_candidates(
    items: list[dict],
    spec: ResourceSpec,
    expected_name: str,
) -> tuple[list[dict], list[str]]:
    active: list[dict] = []
    skipped_states: list[str] = []
    for item in items:
        if item.get(spec.name_field) != expected_name:
            continue
        state = str(item.get(spec.state_field) or "").upper()
        if state in BLOCKED_LIFECYCLE_STATES or state not in spec.allowed_states:
            skipped_states.append(state or "UNKNOWN")
            continue
        if item.get("id"):
            active.append(item)
    return active, skipped_states


def write_summary(summary_path: str | None, rows: list[tuple[str, str, str]], dry_run: bool) -> None:
    if not summary_path:
        return
    mode = "dry-run" if dry_run else "apply"
    lines = [
        f"### Reconciliacao de state OCI ({mode})",
        "",
        "| Recurso | Status | Detalhe |",
        "|---|---|---|",
    ]
    for address, status, detail in rows:
        safe_detail = redact_sensitive(detail).replace("|", "\\|").replace("\n", " ").strip()
        lines.append(f"| `{address}` | `{status}` | {safe_detail or '-'} |")
    lines.append("")
    with open(summary_path, "a", encoding="utf-8") as handle:
        handle.write("\n".join(lines))


def reconcile(
    target: str,
    tf_client: TerraformClient,
    oci_client: OciClient,
    tenancy_ocid: str,
    compartment_ocid: str,
    env: dict[str, str],
    dry_run: bool,
    summary_path: str | None,
) -> int:
    specs = build_specs(target)
    state_addresses = tf_client.list_state_addresses()
    context: dict[str, str] = {}
    if env.get("TF_VAR_vcn_id"):
        context["vcn_id"] = env["TF_VAR_vcn_id"].strip()

    rows: list[tuple[str, str, str]] = []
    import_failures = 0

    # Pre-carrega IDs de pais que ja estejam no state para evitar consultas desnecessarias
    for spec in specs:
        if spec.provides_key and spec.address in state_addresses:
            existing_parent = tf_client.read_resource_id(spec.address)
            if existing_parent:
                context[spec.provides_key] = existing_parent

    for spec in specs:
        if spec.address in state_addresses:
            log_status(spec.address, "already_in_state")
            rows.append((spec.address, "already_in_state", ""))
            continue

        expected_name = (
            spec.match_name_env_resolver(env)
            if spec.match_name_env_resolver
            else spec.match_name
        )
        if not expected_name:
            detail = "nome esperado indisponivel no ambiente"
            log_status(spec.address, "skipped_name_unavailable", detail)
            rows.append((spec.address, "skipped_name_unavailable", detail))
            continue

        if spec.parent_key and spec.parent_key not in context:
            detail = f"dependencia {spec.parent_key} ausente ou ambigua"
            log_status(spec.address, "skipped_parent_missing", detail)
            rows.append((spec.address, "skipped_parent_missing", detail))
            continue

        cli_args = list(spec.service_args) + [
            "--compartment-id",
            resolve_scope_id(spec, tenancy_ocid, compartment_ocid),
            "--all",
        ]
        if spec.parent_key and spec.parent_cli_flag:
            cli_args += [spec.parent_cli_flag, context[spec.parent_key]]

        try:
            payload = oci_client.run_json(cli_args)
        except PermissionError as exc:
            detail = f"permissao insuficiente ou recurso nao acessivel: {exc}"
            log_status(spec.address, "skipped_permission", detail)
            rows.append((spec.address, "skipped_permission", detail))
            continue
        except RuntimeError as exc:
            detail = f"erro na consulta OCI CLI: {exc}"
            log_status(spec.address, "skipped_query_error", detail)
            rows.append((spec.address, "skipped_query_error", detail))
            continue

        items = oci_client.extract_items(payload, spec.data_path)
        matches, skipped_states = filter_candidates(items, spec, expected_name)

        if spec.vcn_match_guard and "vcn_id" in context and matches:
            matches = [m for m in matches if m.get("vcn-id") == context["vcn_id"]]

        if spec.subnet_vcn_guard and "vcn_id" in context and matches:
            filtered: list[dict] = []
            for candidate in matches:
                try:
                    subnet_id = oci_client.get_db_system_subnet_id(candidate["id"])
                    if subnet_id and oci_client.get_subnet_vcn_id(subnet_id) == context["vcn_id"]:
                        filtered.append(candidate)
                    else:
                        skipped_states.append("OTHER_VCN")
                except (PermissionError, RuntimeError):
                    skipped_states.append("SUBNET_CHECK_ERROR")
            matches = filtered

        if not matches:
            if skipped_states:
                states_text = ",".join(sorted(set(skipped_states)))
                detail = f"estados ignorados: {states_text}"
                log_status(spec.address, "skipped_state", detail)
                rows.append((spec.address, "skipped_state", detail))
            else:
                log_status(spec.address, "not_found")
                rows.append((spec.address, "not_found", ""))
            continue

        if len(matches) > 1:
            detail = f"{len(matches)} recursos ativos com mesmo nome; importacao ignorada por seguranca"
            log_status(spec.address, "skipped_ambiguous", detail)
            rows.append((spec.address, "skipped_ambiguous", detail))
            continue

        matched_id = str(matches[0]["id"])
        if spec.provides_key:
            context[spec.provides_key] = matched_id

        if dry_run:
            log_status(spec.address, "would_import", f"match unico em estado valido")
            rows.append((spec.address, "would_import", "match unico em estado valido"))
            continue

        ok, err_detail = tf_client.import_resource(spec.address, matched_id)
        if ok:
            state_addresses.add(spec.address)
            log_status(spec.address, "imported")
            rows.append((spec.address, "imported", ""))
        elif "Resource already managed by Terraform" in err_detail:
            state_addresses.add(spec.address)
            log_status(spec.address, "already_in_state")
            rows.append((spec.address, "already_in_state", ""))
        else:
            import_failures += 1
            log_status(spec.address, "import_error", err_detail[:240])
            rows.append((spec.address, "import_error", err_detail[:240]))

    write_summary(summary_path, rows, dry_run)
    return 1 if import_failures > 0 else 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Reconcilia recursos OCI existentes fora do terraform.tfstate via terraform import."
    )
    parser.add_argument(
        "--target",
        required=True,
        choices=("oci-data", "oci-k8s"),
        help="Ambiente OCI alvo.",
    )
    parser.add_argument(
        "--working-dir",
        default=".",
        help="Diretorio Terraform ja inicializado com terraform init.",
    )
    parser.add_argument(
        "--region",
        default=os.environ.get("OCI_CLI_REGION") or os.environ.get("OCI_REGION") or "sa-saopaulo-1",
        help="Regiao OCI.",
    )
    parser.add_argument(
        "--auth",
        default=os.environ.get("OCI_CLI_AUTH", "api_key"),
        help="Modo de autenticacao OCI CLI.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Apenas diagnostica e registra recursos importaveis sem alterar o state.",
    )
    parser.add_argument(
        "--summary-file",
        default=os.environ.get("GITHUB_STEP_SUMMARY") or None,
        help="Arquivo Markdown opcional para publicar tabela de resumo.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    tenancy_ocid = (
        os.environ.get("OCI_CLI_TENANCY")
        or os.environ.get("OCI_TENANCY_OCID")
        or os.environ.get("TF_VAR_tenancy_ocid")
        or ""
    ).strip()
    compartment_ocid = (
        os.environ.get("OCI_CLI_COMPARTMENT")
        or os.environ.get("OCI_COMPARTMENT_OCID")
        or os.environ.get("TF_VAR_compartment_ocid")
        or ""
    ).strip()

    if not tenancy_ocid or not compartment_ocid:
        print(
            "[reconcile] ERRO: variaveis OCI_CLI_TENANCY e OCI_CLI_COMPARTMENT sao obrigatorias.",
            file=sys.stderr,
        )
        return 1

    tf_client = TerraformClient(working_dir=args.working_dir)
    oci_client = OciClient(region=args.region, auth_mode=args.auth)
    return reconcile(
        target=args.target,
        tf_client=tf_client,
        oci_client=oci_client,
        tenancy_ocid=tenancy_ocid,
        compartment_ocid=compartment_ocid,
        env=dict(os.environ),
        dry_run=args.dry_run,
        summary_path=args.summary_file,
    )


if __name__ == "__main__":
    raise SystemExit(main())
