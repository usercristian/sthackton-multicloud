#!/usr/bin/env python3
"""Idempotent pre-destroy cleanup for orphaned AWS VPC dependencies.

Designed for SolidaryTech destroy flows (destroy-finops / destroy-all) to
prevent EC2 VPC DependencyViolation errors caused by out-of-state resources
(Load Balancers, Target Groups, VPC Peering Connections, VPC Endpoints,
detached ENIs, and non-default Kubernetes/Traefik Security Groups).

Strictly filters VPCs by the SolidaryTech project tag and never deletes
default Security Groups or Terraform-managed aws-data Security Groups.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from typing import Any


def log(msg: str) -> None:
    print(f"[aws-vpc-cleanup] {msg}", flush=True)


def run_aws_json(args: list[str], region: str, *, allow_error: bool = False) -> dict[str, Any] | None:
    cmd = ["aws", *args, "--region", region, "--output", "json"]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        if allow_error:
            return None
        stderr = (proc.stderr or "").strip().splitlines()
        summary = stderr[-1] if stderr else f"exit={proc.returncode}"
        raise RuntimeError(f"aws {' '.join(args[:2])} failed: {summary}")
    out = (proc.stdout or "").strip()
    if not out:
        return {}
    return json.loads(out)


def run_aws_ok(args: list[str], region: str) -> tuple[bool, str]:
    cmd = ["aws", *args, "--region", region]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode == 0:
        return True, ""
    stderr = (proc.stderr or "").strip().splitlines()
    return False, stderr[-1] if stderr else f"exit={proc.returncode}"


def tags_to_dict(tags: list[dict[str, Any]] | None) -> dict[str, str]:
    result: dict[str, str] = {}
    for item in tags or []:
        key = item.get("Key")
        val = item.get("Value")
        if key is not None and val is not None:
            result[str(key)] = str(val)
    return result


def discover_project_vpcs(
    region: str,
    explicit_vpc_ids: list[str],
    project_tag: str,
    vpc_name: str,
) -> list[str]:
    found: set[str] = set()

    # 1. Discover VPCs tagged with Project=<project_tag>
    data = run_aws_json(
        [
            "ec2",
            "describe-vpcs",
            "--filters",
            f"Name=tag:Project,Values={project_tag}",
        ],
        region,
        allow_error=True,
    )
    for vpc in (data or {}).get("Vpcs") or []:
        vid = vpc.get("VpcId")
        if vid:
            found.add(vid)

    # 2. Verify explicit VPC IDs strictly belong to Project=<project_tag>
    for vid in explicit_vpc_ids:
        if not vid or vid in found:
            continue
        vpc_data = run_aws_json(
            ["ec2", "describe-vpcs", "--vpc-ids", vid],
            region,
            allow_error=True,
        )
        vpcs = (vpc_data or {}).get("Vpcs") or []
        if not vpcs:
            log(f"VPC {vid} no longer exists; skipping.")
            continue
        tags = tags_to_dict(vpcs[0].get("Tags"))
        if tags.get("Project") == project_tag or tags.get("Name") == vpc_name:
            found.add(vid)
        else:
            log(f"VPC {vid} skipped: missing Project={project_tag} tag.")

    return sorted(found)


def cleanup_classic_elbs(region: str, vpc_id: str, dry_run: bool) -> bool:
    data = run_aws_json(["elb", "describe-load-balancers"], region, allow_error=True)
    lbs = [
        lb
        for lb in (data or {}).get("LoadBalancerDescriptions") or []
        if lb.get("VPCId") == vpc_id
    ]
    if not lbs:
        return False
    for lb in lbs:
        name = lb.get("LoadBalancerName")
        if not name:
            continue
        if dry_run:
            log(f"[dry-run] Would delete Classic ELB {name} in {vpc_id}.")
            continue
        ok, err = run_aws_ok(["elb", "delete-load-balancer", "--load-balancer-name", name], region)
        if ok:
            log(f"Deleted Classic ELB {name} in {vpc_id}.")
        else:
            log(f"Warning: failed deleting Classic ELB {name}: {err}")
    return True


def cleanup_elbv2_lbs(region: str, vpc_id: str, dry_run: bool, wait_seconds: int) -> bool:
    data = run_aws_json(["elbv2", "describe-load-balancers"], region, allow_error=True)
    lbs = [
        lb
        for lb in (data or {}).get("LoadBalancers") or []
        if lb.get("VpcId") == vpc_id
    ]
    if not lbs:
        return False
    target_arns: list[str] = []
    for lb in lbs:
        arn = lb.get("LoadBalancerArn")
        name = lb.get("LoadBalancerName", arn)
        if not arn:
            continue
        target_arns.append(arn)
        if dry_run:
            log(f"[dry-run] Would delete ELBv2 {name} in {vpc_id}.")
            continue
        ok, err = run_aws_ok(["elbv2", "delete-load-balancer", "--load-balancer-arn", arn], region)
        if ok:
            log(f"Deleted ELBv2 {name} in {vpc_id}.")
        else:
            log(f"Warning: failed deleting ELBv2 {name}: {err}")

    if dry_run or not target_arns or wait_seconds <= 0:
        return True

    deadline = time.monotonic() + wait_seconds
    while time.monotonic() < deadline:
        check = run_aws_json(["elbv2", "describe-load-balancers"], region, allow_error=True)
        remaining = {
            lb.get("LoadBalancerArn")
            for lb in (check or {}).get("LoadBalancers") or []
            if lb.get("VpcId") == vpc_id
        }
        if not (remaining & set(target_arns)):
            log(f"All ELBv2 load balancers in {vpc_id} finished deleting.")
            break
        time.sleep(5)
    return True


def cleanup_target_groups(region: str, vpc_id: str, dry_run: bool) -> None:
    data = run_aws_json(["elbv2", "describe-target-groups"], region, allow_error=True)
    tgs = [
        tg
        for tg in (data or {}).get("TargetGroups") or []
        if tg.get("VpcId") == vpc_id
    ]
    for tg in tgs:
        arn = tg.get("TargetGroupArn")
        name = tg.get("TargetGroupName", arn)
        if not arn:
            continue
        if dry_run:
            log(f"[dry-run] Would delete Target Group {name} in {vpc_id}.")
            continue
        ok, err = run_aws_ok(["elbv2", "delete-target-group", "--target-group-arn", arn], region)
        if ok:
            log(f"Deleted Target Group {name} in {vpc_id}.")
        else:
            log(f"Warning: failed deleting Target Group {name}: {err}")


def cleanup_vpc_peering(region: str, vpc_id: str, dry_run: bool) -> None:
    seen: set[str] = set()
    for filter_key in ("requester-vpc-info.vpc-id", "accepter-vpc-info.vpc-id"):
        data = run_aws_json(
            [
                "ec2",
                "describe-vpc-peering-connections",
                "--filters",
                f"Name={filter_key},Values={vpc_id}",
            ],
            region,
            allow_error=True,
        )
        for conn in (data or {}).get("VpcPeeringConnections") or []:
            pid = conn.get("VpcPeeringConnectionId")
            state = (conn.get("Status") or {}).get("Code", "")
            if not pid or pid in seen or state in ("deleted", "deleting", "failed", "rejected"):
                continue
            seen.add(pid)
            if dry_run:
                log(f"[dry-run] Would delete VPC Peering Connection {pid} ({state}).")
                continue
            ok, err = run_aws_ok(
                ["ec2", "delete-vpc-peering-connection", "--vpc-peering-connection-id", pid],
                region,
            )
            if ok:
                log(f"Deleted VPC Peering Connection {pid}.")
            else:
                log(f"Warning: failed deleting VPC Peering Connection {pid}: {err}")


def cleanup_vpc_endpoints(region: str, vpc_id: str, dry_run: bool) -> None:
    data = run_aws_json(
        [
            "ec2",
            "describe-vpc-endpoints",
            "--filters",
            f"Name=vpc-id,Values={vpc_id}",
        ],
        region,
        allow_error=True,
    )
    endpoint_ids = [
        ep.get("VpcEndpointId")
        for ep in (data or {}).get("VpcEndpoints") or []
        if ep.get("VpcEndpointId") and ep.get("State") not in ("deleted", "deleting")
    ]
    if not endpoint_ids:
        return
    if dry_run:
        log(f"[dry-run] Would delete VPC Endpoints {endpoint_ids} in {vpc_id}.")
        return
    ok, err = run_aws_ok(
        ["ec2", "delete-vpc-endpoints", "--vpc-endpoint-ids", *endpoint_ids],
        region,
    )
    if ok:
        log(f"Deleted VPC Endpoints {endpoint_ids} in {vpc_id}.")
    else:
        log(f"Warning: failed deleting VPC Endpoints in {vpc_id}: {err}")


def cleanup_available_enis(region: str, vpc_id: str, dry_run: bool, wait_seconds: int) -> None:
    deadline = time.monotonic() + (0 if dry_run else max(wait_seconds, 0))
    while True:
        data = run_aws_json(
            [
                "ec2",
                "describe-network-interfaces",
                "--filters",
                f"Name=vpc-id,Values={vpc_id}",
            ],
            region,
            allow_error=True,
        )
        enis = (data or {}).get("NetworkInterfaces") or []
        available = [e for e in enis if e.get("Status") == "available"]
        detaching = [
            e
            for e in enis
            if (e.get("Attachment") or {}).get("Status") == "detaching"
        ]
        for eni in available:
            eid = eni.get("NetworkInterfaceId")
            if not eid:
                continue
            if dry_run:
                log(f"[dry-run] Would delete available ENI {eid} in {vpc_id}.")
                continue
            ok, err = run_aws_ok(
                ["ec2", "delete-network-interface", "--network-interface-id", eid],
                region,
            )
            if ok:
                log(f"Deleted available ENI {eid} in {vpc_id}.")
            else:
                log(f"Warning: failed deleting ENI {eid}: {err}")
        if dry_run or not detaching or time.monotonic() >= deadline:
            break
        time.sleep(5)


def filter_sg_permissions_referencing(
    permissions: list[dict[str, Any]], target_sg_ids: set[str]
) -> list[dict[str, Any]]:
    matched: list[dict[str, Any]] = []
    for perm in permissions:
        pairs = [
            p
            for p in perm.get("UserIdGroupPairs") or []
            if p.get("GroupId") in target_sg_ids
        ]
        if not pairs:
            continue
        entry: dict[str, Any] = {
            "IpProtocol": perm.get("IpProtocol", "-1"),
            "UserIdGroupPairs": pairs,
        }
        if "FromPort" in perm:
            entry["FromPort"] = perm["FromPort"]
        if "ToPort" in perm:
            entry["ToPort"] = perm["ToPort"]
        matched.append(entry)
    return matched


def cleanup_orphan_security_groups(
    region: str,
    vpc_id: str,
    preserve_sg_ids: set[str],
    dry_run: bool,
) -> None:
    data = run_aws_json(
        [
            "ec2",
            "describe-security-groups",
            "--filters",
            f"Name=vpc-id,Values={vpc_id}",
        ],
        region,
        allow_error=True,
    )
    sgs = (data or {}).get("SecurityGroups") or []
    candidate_ids: set[str] = set()
    candidates: list[dict[str, Any]] = []

    for sg in sgs:
        sg_id = sg.get("GroupId")
        sg_name = sg.get("GroupName", "")
        if not sg_id or sg_name == "default":
            continue
        if sg_id in preserve_sg_ids:
            log(f"Preserving explicit SG {sg_id} ({sg_name}).")
            continue
        tags = tags_to_dict(sg.get("Tags"))
        if tags.get("ManagedBy") == "Terraform-AWS" and tags.get("Layer") == "aws-data":
            log(f"Preserving Terraform aws-data SG {sg_id} ({sg_name}).")
            continue
        if sg_name == "solidarytech-sg-pg-replica":
            log(f"Preserving replica SG {sg_id} ({sg_name}).")
            continue
        candidate_ids.add(sg_id)
        candidates.append(sg)

    if not candidates:
        return

    # Revoke cross-SG ingress/egress rules referencing candidate SGs first
    for sg in sgs:
        sg_id = sg.get("GroupId")
        if not sg_id:
            continue
        ingress_refs = filter_sg_permissions_referencing(sg.get("IpPermissions") or [], candidate_ids)
        if ingress_refs:
            if dry_run:
                log(f"[dry-run] Would revoke ingress SG references on {sg_id}.")
            else:
                ok, err = run_aws_ok(
                    [
                        "ec2",
                        "revoke-security-group-ingress",
                        "--group-id",
                        sg_id,
                        "--ip-permissions",
                        json.dumps(ingress_refs),
                    ],
                    region,
                )
                if not ok:
                    log(f"Warning: failed revoking ingress refs on {sg_id}: {err}")

        egress_refs = filter_sg_permissions_referencing(
            sg.get("IpPermissionsEgress") or [], candidate_ids
        )
        if egress_refs:
            if dry_run:
                log(f"[dry-run] Would revoke egress SG references on {sg_id}.")
            else:
                ok, err = run_aws_ok(
                    [
                        "ec2",
                        "revoke-security-group-egress",
                        "--group-id",
                        sg_id,
                        "--ip-permissions",
                        json.dumps(egress_refs),
                    ],
                    region,
                )
                if not ok:
                    log(f"Warning: failed revoking egress refs on {sg_id}: {err}")

    for sg in candidates:
        sg_id = sg.get("GroupId")
        sg_name = sg.get("GroupName", sg_id)
        if not sg_id:
            continue
        if dry_run:
            log(f"[dry-run] Would delete orphan SG {sg_id} ({sg_name}) in {vpc_id}.")
            continue
        ok, err = run_aws_ok(["ec2", "delete-security-group", "--group-id", sg_id], region)
        if ok:
            log(f"Deleted orphan SG {sg_id} ({sg_name}) in {vpc_id}.")
        elif "InvalidGroup.NotFound" in err:
            log(f"SG {sg_id} ({sg_name}) already absent.")
        else:
            log(f"Warning: could not delete SG {sg_id} ({sg_name}) yet: {err}")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Clean up orphaned AWS VPC dependencies.")
    parser.add_argument("--region", required=True, help="AWS region (e.g. us-east-1)")
    parser.add_argument("--vpc-id", action="append", default=[], help="Explicit VPC ID (repeatable)")
    parser.add_argument(
        "--preserve-sg-id",
        action="append",
        default=[],
        help="Security Group ID to preserve (repeatable)",
    )
    parser.add_argument("--project-tag", default="SolidaryTech", help="Required Project tag value")
    parser.add_argument(
        "--vpc-name",
        default="solidarytech-aws-data-vpc",
        help="Fallback Name tag matching the managed project VPC",
    )
    parser.add_argument(
        "--wait-seconds",
        type=int,
        default=120,
        help="Max seconds to wait for LB deletion / ENI detachment",
    )
    parser.add_argument("--dry-run", action="store_true", help="Report actions without deleting")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    vpcs = discover_project_vpcs(
        region=args.region,
        explicit_vpc_ids=[v for v in args.vpc_id if v],
        project_tag=args.project_tag,
        vpc_name=args.vpc_name,
    )
    if not vpcs:
        log(f"No VPCs matching Project={args.project_tag} found in {args.region}; nothing to clean.")
        return 0

    preserve_sg_ids = {s for s in args.preserve_sg_id if s}
    for vpc_id in vpcs:
        log(f"Processing VPC {vpc_id} (dry_run={args.dry_run}).")
        deleted_clb = cleanup_classic_elbs(args.region, vpc_id, args.dry_run)
        deleted_v2 = cleanup_elbv2_lbs(args.region, vpc_id, args.dry_run, args.wait_seconds)
        if (deleted_clb or deleted_v2) and not args.dry_run:
            time.sleep(5)
        cleanup_target_groups(args.region, vpc_id, args.dry_run)
        cleanup_vpc_peering(args.region, vpc_id, args.dry_run)
        cleanup_vpc_endpoints(args.region, vpc_id, args.dry_run)
        cleanup_available_enis(args.region, vpc_id, args.dry_run, args.wait_seconds)
        cleanup_orphan_security_groups(args.region, vpc_id, preserve_sg_ids, args.dry_run)

    log("Pre-destroy VPC dependency cleanup finished.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
