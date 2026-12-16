#!/usr/bin/env python3
"""Autodescoberta de contexto AWS e OCI para workflows Terraform e EKS."""

import argparse
from datetime import datetime, timezone
import ipaddress
import json
import os
import subprocess
import sys
from pathlib import Path
from urllib.parse import unquote

DEFAULT_REGION = "us-east-1"
DEFAULT_OCI_REGION = "sa-saopaulo-1"
DEFAULT_LAB_ROLE_NAME = "LabRole"
DEFAULT_INSTANCE_PROFILE_NAME = "LabInstanceProfile"
DEFAULT_OCI_FALLBACK_CIDR = "10.0.0.0/16"
DEFAULT_PROJECT_TAG = "SolidaryTech"
DEFAULT_ENVIRONMENT_TAG = "Production"
CANDIDATE_IAM_ROLES = (
    "LabEksClusterRole",
    "LabEksNodeRole",
    "LabRole",
    "eksClusterRole",
    "AmazonEKSClusterRole",
    "AmazonEKSNodeRole",
    "eksNodeRole",
)


class DiscoveryError(RuntimeError):
    """Erro operacional controlado durante a autodescoberta de recursos."""


def mask_account_id(text: str, account_id: str) -> str:
    """Mascara o ID completo da conta AWS em qualquer string de log."""
    if not account_id or len(account_id) < 4:
        return text
    return text.replace(account_id, f"****{account_id[-4:]}")


def run_cli_json(cmd: list[str], *, allow_failure: bool = False):
    """Executa um comando CLI externo e retorna o JSON decodificado."""
    result = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        if allow_failure:
            return None
        stderr_snippet = " ".join((result.stderr or "").strip().split())[:240]
        raise DiscoveryError(
            f"Falha ao executar '{' '.join(cmd[:3])}': {stderr_snippet or 'erro desconhecido'}"
        )
    stdout = (result.stdout or "").strip()
    if not stdout:
        return None
    try:
        return json.loads(stdout)
    except json.JSONDecodeError as exc:
        if allow_failure:
            return None
        raise DiscoveryError(
            f"Saída JSON inválida retornada por '{' '.join(cmd[:3])}'."
        ) from exc


def extract_service_principals(policy_doc) -> list[str]:
    """Extrai service principals confiáveis de um AssumeRolePolicyDocument."""
    if isinstance(policy_doc, str):
        try:
            policy_doc = json.loads(unquote(policy_doc))
        except Exception:
            return []
    if not isinstance(policy_doc, dict):
        return []
    statements = policy_doc.get("Statement", [])
    if isinstance(statements, dict):
        statements = [statements]
    services: set[str] = set()
    for stmt in statements:
        if not isinstance(stmt, dict) or stmt.get("Effect") != "Allow":
            continue
        principal = stmt.get("Principal") or {}
        if not isinstance(principal, dict):
            continue
        service_val = principal.get("Service")
        if isinstance(service_val, str):
            services.add(service_val)
        elif isinstance(service_val, list):
            services.update(str(item) for item in service_val)
    return sorted(services)


def discover_caller_identity(runner=run_cli_json) -> dict[str, str]:
    """Obtém conta e ARN ativos via STS e resolve LabRole/LabInstanceProfile."""
    data = runner(["aws", "sts", "get-caller-identity", "--output", "json"])
    if not isinstance(data, dict) or not data.get("Account"):
        raise DiscoveryError(
            "Não foi possível obter a identidade AWS via sts get-caller-identity."
        )
    account_id = str(data["Account"]).strip()
    if not (account_id.isdigit() and len(account_id) == 12):
        raise DiscoveryError("Account ID retornado pelo STS tem formato inválido.")

    lab_role_arn = f"arn:aws:iam::{account_id}:role/{DEFAULT_LAB_ROLE_NAME}"
    lab_role_info = runner(
        ["aws", "iam", "get-role", "--role-name", DEFAULT_LAB_ROLE_NAME, "--output", "json"],
        allow_failure=True,
    )
    if isinstance(lab_role_info, dict) and (lab_role_info.get("Role") or {}).get("Arn"):
        lab_role_arn = lab_role_info["Role"]["Arn"]

    return {
        "account_id": account_id,
        "masked_account": f"****{account_id[-4:]}",
        "caller_arn": str(data.get("Arn", "")),
        "lab_role_arn": lab_role_arn,
        "lab_instance_profile_name": DEFAULT_INSTANCE_PROFILE_NAME,
    }


def _tags_to_dict(tags_list) -> dict[str, str]:
    if not isinstance(tags_list, list):
        return {}
    return {
        str(item.get("Key", "")): str(item.get("Value", ""))
        for item in tags_list
        if isinstance(item, dict) and item.get("Key")
    }


def discover_vpc_and_subnets(region: str, runner=run_cli_json) -> dict[str, object]:
    """Localiza a VPC SolidaryTech (Production) e sub-redes em >=2 AZs."""
    vpcs_resp = runner(
        [
            "aws",
            "ec2",
            "describe-vpcs",
            "--region",
            region,
            "--filters",
            f"Name=tag:Project,Values={DEFAULT_PROJECT_TAG}",
            f"Name=tag:Environment,Values={DEFAULT_ENVIRONMENT_TAG}",
            "Name=state,Values=available",
            "--output",
            "json",
        ]
    )
    vpcs = (vpcs_resp or {}).get("Vpcs") or []
    if not vpcs:
        raise DiscoveryError(
            f"Nenhuma VPC disponível encontrada com tags Project={DEFAULT_PROJECT_TAG} "
            f"e Environment={DEFAULT_ENVIRONMENT_TAG} em {region}. Execute aws-data primeiro."
        )
    if len(vpcs) > 1:
        named = [
            v for v in vpcs if _tags_to_dict(v.get("Tags")).get("Name") == "solidarytech-aws-data-vpc"
        ]
        if len(named) == 1:
            vpcs = named
        else:
            raise DiscoveryError(
                f"Encontradas {len(vpcs)} VPCs com Project={DEFAULT_PROJECT_TAG} e "
                f"Environment={DEFAULT_ENVIRONMENT_TAG}; impossível desambiguar automaticamente."
            )
    vpc_id = vpcs[0]["VpcId"]

    subnets_resp = runner(
        [
            "aws",
            "ec2",
            "describe-subnets",
            "--region",
            region,
            "--filters",
            f"Name=vpc-id,Values={vpc_id}",
            f"Name=tag:Project,Values={DEFAULT_PROJECT_TAG}",
            "--output",
            "json",
        ]
    )
    all_subnets = (subnets_resp or {}).get("Subnets") or []
    if not all_subnets:
        raise DiscoveryError(
            f"Nenhuma sub-rede tagged com Project={DEFAULT_PROJECT_TAG} encontrada na VPC {vpc_id}."
        )

    public_subnets = [
        s
        for s in all_subnets
        if _tags_to_dict(s.get("Tags")).get("Tier") == "public"
        or _tags_to_dict(s.get("Tags")).get("kubernetes.io/role/elb") == "1"
    ]
    selected_pool = public_subnets if len(public_subnets) >= 2 else all_subnets
    selected_pool = sorted(
        selected_pool, key=lambda s: (s.get("AvailabilityZone", ""), s.get("SubnetId", ""))
    )

    azs = {s.get("AvailabilityZone") for s in selected_pool if s.get("AvailabilityZone")}
    if len(selected_pool) < 2 or len(azs) < 2:
        raise DiscoveryError(
            f"EKS exige ao menos 2 sub-redes em Availability Zones distintas na VPC {vpc_id}; "
            f"encontradas {len(selected_pool)} sub-rede(s) em {len(azs)} AZ(s)."
        )

    subnet_ids = [s["SubnetId"] for s in selected_pool]
    return {
        "vpc_id": vpc_id,
        "subnet_ids": subnet_ids,
        "availability_zones": sorted(azs),
    }


def discover_eks_iam_roles(runner=run_cli_json) -> dict[str, str]:
    """Descobre duas roles distintas confiáveis por eks.amazonaws.com e ec2.amazonaws.com."""
    roles_resp = runner(
        ["aws", "iam", "list-roles", "--max-items", "100", "--output", "json"],
        allow_failure=True,
    )
    roles = []
    discovery_mode = "list-roles"
    if isinstance(roles_resp, dict) and isinstance(roles_resp.get("Roles"), list):
        roles = roles_resp["Roles"]
    else:
        discovery_mode = "get-role"
        for role_name in CANDIDATE_IAM_ROLES:
            role_resp = runner(
                ["aws", "iam", "get-role", "--role-name", role_name, "--output", "json"],
                allow_failure=True,
            )
            if isinstance(role_resp, dict) and isinstance(role_resp.get("Role"), dict):
                roles.append(role_resp["Role"])

    eks_candidates: list[dict[str, object]] = []
    ec2_candidates: list[dict[str, object]] = []

    for role in roles:
        name = str(role.get("RoleName", ""))
        arn = str(role.get("Arn", ""))
        path = str(role.get("Path", ""))
        if not name or not arn:
            continue
        if path.startswith("/aws-service-role/") or name.startswith("AWSServiceRoleFor"):
            continue
        services = extract_service_principals(role.get("AssumeRolePolicyDocument"))
        has_eks = "eks.amazonaws.com" in services
        has_ec2 = "ec2.amazonaws.com" in services
        entry = {
            "name": name,
            "arn": arn,
            "has_eks": has_eks,
            "has_ec2": has_ec2,
            "eks_only": has_eks and not has_ec2,
            "ec2_only": has_ec2 and not has_eks,
        }
        if has_eks:
            eks_candidates.append(entry)
        if has_ec2:
            ec2_candidates.append(entry)

    def cluster_role_rank(role_entry: dict[str, object]) -> tuple[int, int, str]:
        name_str = str(role_entry["name"])
        low = name_str.lower()
        if "labeksclusterrole" in low or "eksclusterrole" in low:
            tier = 0
        elif "eks" in low and bool(role_entry["eks_only"]):
            tier = 1
        elif bool(role_entry["eks_only"]):
            tier = 2
        elif name_str == DEFAULT_LAB_ROLE_NAME:
            tier = 3
        else:
            tier = 4
        return (tier, 0 if "labeksclusterrole" in low else 1, name_str)

    def node_role_rank(role_entry: dict[str, object]) -> tuple[int, int, str]:
        name_str = str(role_entry["name"])
        low = name_str.lower()
        if "labeksnoderole" in low or "eksnoderole" in low:
            tier = 0
        elif name_str == DEFAULT_LAB_ROLE_NAME:
            tier = 1
        elif "eks" in low and "node" in low:
            tier = 2
        elif not name_str.upper().startswith("EMR_"):
            tier = 3
        else:
            # EMR_EC2_DefaultRole não possui AmazonEC2ContainerRegistryReadOnly;
            # permanece como último recurso para evitar ImagePullBackOff nos add-ons do EKS.
            tier = 4
        return (tier, 0 if "labeksnoderole" in low else 1, name_str)

    eks_candidates.sort(key=cluster_role_rank)
    ec2_candidates.sort(key=node_role_rank)

    chosen_cluster = None
    chosen_node = None
    for c in eks_candidates:
        for n in ec2_candidates:
            if c["arn"] != n["arn"]:
                chosen_cluster = c
                chosen_node = n
                break
        if chosen_cluster is not None:
            break

    if chosen_cluster is None or chosen_node is None:
        eks_names = [str(r["name"]) for r in eks_candidates] or ["nenhuma"]
        ec2_names = [str(r["name"]) for r in ec2_candidates] or ["nenhuma"]
        raise DiscoveryError(
            "Autodescoberta IAM para aws-eks falhou: são necessários dois papéis IAM distintos "
            "(cluster_role_arn confiável por eks.amazonaws.com e node_role_arn confiável por "
            f"ec2.amazonaws.com). Modo='{discovery_mode}'; candidatas EKS={', '.join(eks_names)}; "
            f"candidatas EC2={', '.join(ec2_names)}. O AWS Academy Learner Lab pode disponibilizar "
            "apenas LabRole compartilhada, o que bloqueia o provisionamento do aws-eks."
        )

    return {
        "cluster_role_arn": str(chosen_cluster["arn"]),
        "cluster_role_name": str(chosen_cluster["name"]),
        "node_role_arn": str(chosen_node["arn"]),
        "node_role_name": str(chosen_node["name"]),
        "iam_discovery_mode": discovery_mode,
    }


POSTGRES_REPLICA_STATE_PRIORITY = {
    "running": 0,
    "pending": 1,
    "stopping": 2,
    "stopped": 3,
}


def _parse_launch_time(value) -> datetime:
    """Converte LaunchTime ISO-8601 da EC2 em datetime UTC para ordenação determinística."""
    raw = str(value or "").strip()
    if not raw:
        return datetime.min.replace(tzinfo=timezone.utc)
    normalized = f"{raw[:-1]}+00:00" if raw.endswith("Z") else raw
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError:
        return datetime.min.replace(tzinfo=timezone.utc)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _validate_private_ip_in_active_vpc(
    region: str,
    vpc_id: str,
    private_ip: ipaddress.IPv4Address,
    runner=run_cli_json,
) -> None:
    """Valida que a VPC está ativa (available) e que o IP privado pertence aos seus CIDRs."""
    vpc_resp = runner(
        [
            "aws",
            "ec2",
            "describe-vpcs",
            "--region",
            region,
            "--vpc-ids",
            vpc_id,
            "--output",
            "json",
        ]
    )
    vpcs = (vpc_resp or {}).get("Vpcs") or []
    if not vpcs:
        raise DiscoveryError(
            f"VPC '{vpc_id}' associada à réplica PostgreSQL não foi encontrada em {region}."
        )
    vpc = vpcs[0]
    vpc_state = str(vpc.get("State", "") or "").strip()
    if vpc_state and vpc_state != "available":
        raise DiscoveryError(
            f"VPC '{vpc_id}' da réplica PostgreSQL não está ativa (estado atual: {vpc_state})."
        )
    cidrs: list[str] = []
    primary_cidr = str(vpc.get("CidrBlock", "") or "").strip()
    if primary_cidr:
        cidrs.append(primary_cidr)
    for assoc in vpc.get("CidrBlockAssociationSet") or []:
        if not isinstance(assoc, dict):
            continue
        assoc_state = str((assoc.get("CidrBlockState") or {}).get("State", "") or "").strip()
        assoc_cidr = str(assoc.get("CidrBlock", "") or "").strip()
        if assoc_cidr and assoc_state in ("", "associated"):
            cidrs.append(assoc_cidr)
    networks = []
    for cidr in cidrs:
        try:
            networks.append(ipaddress.IPv4Network(cidr, strict=False))
        except ValueError:
            continue
    if not networks:
        raise DiscoveryError(
            f"VPC '{vpc_id}' não retornou blocos CIDR IPv4 válidos para validação do PrivateIpAddress."
        )
    if not any(private_ip in network for network in networks):
        raise DiscoveryError(
            f"PrivateIpAddress '{private_ip}' da réplica PostgreSQL não pertence aos CIDRs ativos da VPC '{vpc_id}'."
        )


def discover_postgres_replica(
    region: str,
    runner=run_cli_json,
    expected_vpc_id: str = "",
) -> dict[str, str]:
    """Localiza a instância EC2 mais recente da réplica PostgreSQL 15 priorizando estado running."""
    resp = runner(
        [
            "aws",
            "ec2",
            "describe-instances",
            "--region",
            region,
            "--filters",
            f"Name=tag:Project,Values={DEFAULT_PROJECT_TAG}",
            "Name=instance-state-name,Values=pending,running,stopping,stopped",
            "--output",
            "json",
        ]
    )
    instances = []
    for reservation in (resp or {}).get("Reservations") or []:
        for inst in reservation.get("Instances") or []:
            state_name = str((inst.get("State") or {}).get("Name", "") or "running").strip().lower()
            if state_name not in POSTGRES_REPLICA_STATE_PRIORITY:
                continue
            tags = _tags_to_dict(inst.get("Tags"))
            if (
                tags.get("Role") == "PostgreSQL-15-Logical-Replica"
                or tags.get("Name") == "solidarytech-aws-pg-replica"
            ):
                instances.append(inst)

    if not instances:
        raise DiscoveryError(
            f"Nenhuma instância EC2 ativa (running ou stopped) da réplica PostgreSQL 15 encontrada em {region} "
            f"(Project={DEFAULT_PROJECT_TAG}). Execute aws-data antes do bootstrap EKS."
        )

    if expected_vpc_id:
        with_vpc = [inst for inst in instances if str(inst.get("VpcId", "") or "").strip()]
        if with_vpc:
            in_expected_vpc = [
                inst for inst in with_vpc if str(inst.get("VpcId", "") or "").strip() == expected_vpc_id
            ]
            if not in_expected_vpc:
                raise DiscoveryError(
                    f"Nenhuma instância EC2 da réplica PostgreSQL encontrada na VPC ativa '{expected_vpc_id}'."
                )
            instances = in_expected_vpc

    # Ordenação determinística: prioriza estado running e, em seguida, LaunchTime mais recente.
    instances.sort(
        key=lambda item: (
            _parse_launch_time(item.get("LaunchTime")),
            str(item.get("InstanceId", "")),
        ),
        reverse=True,
    )
    instances.sort(
        key=lambda item: POSTGRES_REPLICA_STATE_PRIORITY.get(
            str((item.get("State") or {}).get("Name", "") or "running").strip().lower(),
            99,
        )
    )

    inst = instances[0]
    private_ip = str(inst.get("PrivateIpAddress", "")).strip()
    if not private_ip:
        raise DiscoveryError("A instância EC2 da réplica PostgreSQL não retornou PrivateIpAddress.")
    try:
        parsed_private_ip = ipaddress.IPv4Address(private_ip)
    except ValueError as exc:
        raise DiscoveryError(
            f"PrivateIpAddress retornado pela réplica PostgreSQL não é IPv4 válido: '{private_ip}'."
        ) from exc
    if not parsed_private_ip.is_private:
        raise DiscoveryError(
            f"PrivateIpAddress retornado pela réplica PostgreSQL não pertence a faixa privada: '{private_ip}'."
        )

    vpc_id = str(inst.get("VpcId", "") or "").strip()
    validation_vpc_id = vpc_id or expected_vpc_id
    if validation_vpc_id:
        _validate_private_ip_in_active_vpc(
            region,
            validation_vpc_id,
            parsed_private_ip,
            runner=runner,
        )

    state_name = str((inst.get("State") or {}).get("Name", "") or "running").strip()
    sgs = inst.get("SecurityGroups") or []
    sg_id = ""
    for sg in sgs:
        if isinstance(sg, dict) and sg.get("GroupName") == "solidarytech-sg-pg-replica":
            sg_id = str(sg.get("GroupId", "")).strip()
            break
    if not sg_id and sgs and isinstance(sgs[0], dict):
        sg_id = str(sgs[0].get("GroupId", "")).strip()

    return {
        "instance_id": str(inst.get("InstanceId", "")),
        "private_ip": private_ip,
        "public_ip": str(inst.get("PublicIpAddress", "") or ""),
        "state": state_name,
        "vpc_id": vpc_id,
        "security_group_id": sg_id,
    }


def discover_eks_cluster(region: str, runner=run_cli_json) -> dict[str, str]:
    """Localiza o cluster EKS ativo tagged com Project=SolidaryTech."""
    listed = runner(["aws", "eks", "list-clusters", "--region", region, "--output", "json"])
    cluster_names = (listed or {}).get("clusters") or []
    if not cluster_names:
        raise DiscoveryError(
            f"Nenhum cluster EKS encontrado na região {region}. Execute infra-multicloud-lifecycle.yml (action=apply) primeiro."
        )

    matches = []
    for name in cluster_names:
        desc = runner(
            ["aws", "eks", "describe-cluster", "--region", region, "--name", name, "--output", "json"],
            allow_failure=True,
        )
        cluster = (desc or {}).get("cluster")
        if not isinstance(cluster, dict):
            continue
        tags = cluster.get("tags") or {}
        if tags.get("Project") == DEFAULT_PROJECT_TAG or name == "solidarytech-eks-primary":
            matches.append(cluster)

    if not matches:
        raise DiscoveryError(
            f"Nenhum cluster EKS com tag Project={DEFAULT_PROJECT_TAG} encontrado em {region}."
        )
    if len(matches) > 1:
        exact = [c for c in matches if c.get("name") == "solidarytech-eks-primary"]
        if len(exact) == 1:
            matches = exact
        else:
            raise DiscoveryError(
                f"Encontrados {len(matches)} clusters EKS com tag Project={DEFAULT_PROJECT_TAG}; "
                "impossível desambiguar automaticamente."
            )

    cluster = matches[0]
    status = str(cluster.get("status", "UNKNOWN"))
    if status != "ACTIVE":
        raise DiscoveryError(
            f"Cluster EKS '{cluster.get('name')}' não está ACTIVE (estado atual: {status})."
        )

    resources_vpc = cluster.get("resourcesVpcConfig") or {}
    cluster_vpc_id = str(resources_vpc.get("vpcId", "") or "").strip()

    return {
        "cluster_name": str(cluster["name"]),
        "cluster_endpoint": str(cluster.get("endpoint", "")),
        "cluster_status": status,
        "vpc_id": cluster_vpc_id,
    }


def discover_oci_authorized_cidrs(
    oci_compartment: str = "",
    oci_config_file: str = "",
    oci_region: str = DEFAULT_OCI_REGION,
    runner=run_cli_json,
) -> dict[str, object]:
    """Descobre o IP público do NAT Gateway da VCN solidarytech na OCI com fallback seguro."""
    if oci_compartment and oci_config_file and Path(oci_config_file).is_file():
        nat_list = runner(
            [
                "oci",
                "--config-file",
                oci_config_file,
                "--auth",
                "api_key",
                "--region",
                oci_region,
                "network",
                "nat-gateway",
                "list",
                "--compartment-id",
                oci_compartment,
                "--lifecycle-state",
                "AVAILABLE",
                "--all",
                "--query",
                "data",
            ],
            allow_failure=True,
        )
        if isinstance(nat_list, list):
            preferred = [
                n for n in nat_list if isinstance(n, dict) and n.get("display-name") == "solidarytech-nat"
            ]
            candidates = preferred or [
                n
                for n in nat_list
                if isinstance(n, dict)
                and (n.get("freeform-tags") or {}).get("Project") in (DEFAULT_PROJECT_TAG, "Solidary Tech")
            ]
            for gw in candidates:
                nat_ip = str(gw.get("nat-ip", "")).strip()
                try:
                    ipaddress.IPv4Address(nat_ip)
                except ValueError:
                    continue
                return {
                    "cidrs": [f"{nat_ip}/32"],
                    "source": "oci-nat-gateway",
                }

    return {
        "cidrs": [DEFAULT_OCI_FALLBACK_CIDR],
        "source": "fallback-vcn-cidr",
    }


def write_kv_file(path_str: str, items: dict[str, str]) -> None:
    """Grava pares KEY=VALUE em GITHUB_ENV ou GITHUB_OUTPUT."""
    if not path_str:
        return
    with Path(path_str).open("a", encoding="utf-8") as handle:
        for key, value in items.items():
            if "\n" in value or "\r" in value:
                raise DiscoveryError(f"Valor inválido com quebra de linha para {key}.")
            handle.write(f"{key}={value}\n")


def run_discovery(
    mode: str,
    region: str,
    *,
    oci_compartment: str = "",
    oci_config_file: str = "",
    oci_region: str = DEFAULT_OCI_REGION,
    runner=run_cli_json,
) -> tuple[dict[str, str], dict[str, str], list[str]]:
    """Executa a autodescoberta conforme o modo e retorna (env_vars, outputs, log_lines)."""
    identity = discover_caller_identity(runner=runner)
    account_id = identity["account_id"]

    env_vars: dict[str, str] = {
        "AWS_REGION": region,
        "AWS_DEFAULT_REGION": region,
        "AWS_MASKED_ACCOUNT": identity["masked_account"],
        "TF_VAR_aws_region": region,
        "TF_VAR_lab_role_arn": identity["lab_role_arn"],
        "TF_VAR_lab_instance_profile_name": identity["lab_instance_profile_name"],
    }
    outputs: dict[str, str] = {
        "masked_account": identity["masked_account"],
    }
    logs: list[str] = [
        f"Identidade STS validada na conta {identity['masked_account']} (região {region})."
    ]

    if mode == "aws-data":
        oci_info = discover_oci_authorized_cidrs(
            oci_compartment=oci_compartment,
            oci_config_file=oci_config_file,
            oci_region=oci_region,
            runner=runner,
        )
        cidrs_json = json.dumps(oci_info["cidrs"], separators=(",", ":"))
        env_vars["TF_VAR_oci_authorized_cidrs"] = cidrs_json
        outputs["oci_authorized_cidrs"] = cidrs_json
        outputs["oci_authorized_cidrs_source"] = str(oci_info["source"])
        logs.append(
            f"CIDRs autorizados da OCI resolvidos ({oci_info['source']}): {cidrs_json}"
        )

    elif mode == "aws-eks":
        net = discover_vpc_and_subnets(region, runner=runner)
        iam_roles = discover_eks_iam_roles(runner=runner)
        subnets_json = json.dumps(net["subnet_ids"], separators=(",", ":"))

        env_vars["TF_VAR_vpc_id"] = str(net["vpc_id"])
        env_vars["TF_VAR_subnet_ids"] = subnets_json
        env_vars["TF_VAR_cluster_role_arn"] = iam_roles["cluster_role_arn"]
        env_vars["TF_VAR_node_role_arn"] = iam_roles["node_role_arn"]

        outputs["vpc_id"] = str(net["vpc_id"])
        outputs["subnet_ids"] = subnets_json
        outputs["cluster_role_name"] = iam_roles["cluster_role_name"]
        outputs["node_role_name"] = iam_roles["node_role_name"]
        logs.append(
            f"VPC descoberta: {net['vpc_id']} com {len(net['subnet_ids'])} sub-redes "
            f"em {', '.join(net['availability_zones'])}."
        )
        logs.append(
            "Papéis IAM distintos resolvidos para EKS: "
            f"cluster={iam_roles['cluster_role_name']}, node={iam_roles['node_role_name']} "
            f"(modo {iam_roles['iam_discovery_mode']})."
        )

    elif mode == "eks-bootstrap":
        cluster = discover_eks_cluster(region, runner=runner)
        replica = discover_postgres_replica(
            region,
            runner=runner,
            expected_vpc_id=cluster.get("vpc_id", ""),
        )

        env_vars["EKS_CLUSTER_NAME"] = cluster["cluster_name"]
        env_vars["AWS_POSTGRES_REPLICA_PRIVATE_IP"] = replica["private_ip"]
        env_vars["AWS_POSTGRES_REPLICA_HOST"] = replica["private_ip"]
        env_vars["AWS_POSTGRES_REPLICA_INSTANCE_ID"] = replica["instance_id"]
        env_vars["AWS_POSTGRES_REPLICA_STATE"] = replica["state"]
        if replica["vpc_id"]:
            env_vars["AWS_POSTGRES_REPLICA_VPC_ID"] = replica["vpc_id"]
        if replica["security_group_id"]:
            env_vars["AWS_POSTGRES_REPLICA_SG_ID"] = replica["security_group_id"]
        if replica["public_ip"]:
            env_vars["AWS_POSTGRES_REPLICA_PUBLIC_IP"] = replica["public_ip"]

        outputs["cluster_name"] = cluster["cluster_name"]
        outputs["cluster_status"] = cluster["cluster_status"]
        outputs["postgres_replica_private_ip"] = replica["private_ip"]
        outputs["postgres_replica_host"] = replica["private_ip"]
        outputs["postgres_replica_instance_id"] = replica["instance_id"]
        outputs["postgres_replica_state"] = replica["state"]
        logs.append(
            f"Cluster EKS descoberto: {cluster['cluster_name']} (status={cluster['cluster_status']})."
        )
        logs.append(
            f"Réplica PostgreSQL 15 descoberta: {replica['instance_id']} "
            f"(estado={replica['state']}, IP privado {replica['private_ip']})."
        )

    else:
        raise DiscoveryError(f"Modo de autodescoberta não suportado: {mode}")

    sanitized_logs = [mask_account_id(line, account_id) for line in logs]
    return env_vars, outputs, sanitized_logs


def main() -> int:
    parser = argparse.ArgumentParser(description="Autodescoberta de contexto AWS/OCI para CI/CD.")
    parser.add_argument(
        "--mode",
        required=True,
        choices=("aws-data", "aws-eks", "eks-bootstrap"),
        help="Contexto de descoberta a executar.",
    )
    parser.add_argument(
        "--region",
        default=os.environ.get("AWS_REGION", DEFAULT_REGION),
        help="Região AWS alvo (padrão: us-east-1).",
    )
    parser.add_argument(
        "--github-env",
        default=os.environ.get("GITHUB_ENV", ""),
        help="Arquivo GITHUB_ENV para exportar variáveis.",
    )
    parser.add_argument(
        "--github-output",
        default=os.environ.get("GITHUB_OUTPUT", ""),
        help="Arquivo GITHUB_OUTPUT para exportar metadados não sensíveis.",
    )
    args = parser.parse_args()

    try:
        env_vars, outputs, logs = run_discovery(
            mode=args.mode,
            region=args.region,
            oci_compartment=os.environ.get("OCI_CLI_COMPARTMENT", ""),
            oci_config_file=os.environ.get("OCI_CONFIG_FILE", ""),
            oci_region=os.environ.get("OCI_CLI_REGION", DEFAULT_OCI_REGION),
        )
    except DiscoveryError as exc:
        print(f"ERRO: {exc}", file=sys.stderr)
        return 1

    write_kv_file(args.github_env, env_vars)
    write_kv_file(args.github_output, outputs)
    for line in logs:
        print(line)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
