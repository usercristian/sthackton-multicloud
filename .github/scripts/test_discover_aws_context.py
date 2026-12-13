#!/usr/bin/env python3
"""Testes unitários locais para .github/scripts/discover-aws-context.py."""

import importlib.util
import json
import tempfile
import unittest
from pathlib import Path
from urllib.parse import quote

MODULE_PATH = Path(__file__).with_name("discover-aws-context.py")
SPEC = importlib.util.spec_from_file_location("discover_aws_context", MODULE_PATH)
assert SPEC and SPEC.loader
discover = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(discover)


class DiscoverAwsContextTests(unittest.TestCase):
    ACCOUNT_ID = "123456789012"

    def _sts_response(self):
        return {
            "Account": self.ACCOUNT_ID,
            "Arn": f"arn:aws:sts::{self.ACCOUNT_ID}:assumed-role/voclabs/user123",
        }

    def test_aws_data_discovers_oci_nat_ip_and_masks_account(self):
        with tempfile.NamedTemporaryFile("w", delete=False) as cfg:
            cfg.write("[DEFAULT]\n")
            cfg_path = cfg.name

        def fake_runner(cmd, *, allow_failure=False):
            if cmd[:3] == ["aws", "sts", "get-caller-identity"]:
                return self._sts_response()
            if cmd[:3] == ["aws", "iam", "get-role"]:
                return {"Role": {"Arn": f"arn:aws:iam::{self.ACCOUNT_ID}:role/LabRole"}}
            if cmd[0] == "oci" and "nat-gateway" in cmd:
                return [
                    {
                        "display-name": "solidarytech-nat",
                        "nat-ip": "198.51.100.42",
                        "freeform-tags": {"Project": "SolidaryTech"},
                    }
                ]
            raise AssertionError(f"Comando inesperado: {cmd}")

        try:
            env_vars, outputs, logs = discover.run_discovery(
                mode="aws-data",
                region="us-east-1",
                oci_compartment="ocid1.compartment.oc1..example",
                oci_config_file=cfg_path,
                runner=fake_runner,
            )
        finally:
            Path(cfg_path).unlink(missing_ok=True)

        self.assertEqual(
            env_vars["TF_VAR_lab_role_arn"],
            f"arn:aws:iam::{self.ACCOUNT_ID}:role/LabRole",
        )
        self.assertEqual(env_vars["TF_VAR_lab_instance_profile_name"], "LabInstanceProfile")
        self.assertEqual(env_vars["TF_VAR_oci_authorized_cidrs"], '["198.51.100.42/32"]')
        self.assertEqual(outputs["oci_authorized_cidrs_source"], "oci-nat-gateway")
        self.assertEqual(outputs["masked_account"], "****9012")
        self.assertTrue(all(self.ACCOUNT_ID not in line for line in logs))

    def test_aws_data_falls_back_to_vcn_cidr_when_oci_inactive(self):
        def fake_runner(cmd, *, allow_failure=False):
            if cmd[:3] == ["aws", "sts", "get-caller-identity"]:
                return self._sts_response()
            if cmd[:3] == ["aws", "iam", "get-role"]:
                return None
            return None

        env_vars, outputs, logs = discover.run_discovery(
            mode="aws-data",
            region="us-east-1",
            runner=fake_runner,
        )

        self.assertEqual(env_vars["TF_VAR_oci_authorized_cidrs"], '["10.0.0.0/16"]')
        self.assertEqual(outputs["oci_authorized_cidrs_source"], "fallback-vcn-cidr")
        self.assertTrue(all(self.ACCOUNT_ID not in line for line in logs))

    def test_aws_eks_discovers_vpc_subnets_and_distinct_roles(self):
        def fake_runner(cmd, *, allow_failure=False):
            if cmd[:3] == ["aws", "sts", "get-caller-identity"]:
                return self._sts_response()
            if cmd[:3] == ["aws", "iam", "get-role"]:
                return {"Role": {"Arn": f"arn:aws:iam::{self.ACCOUNT_ID}:role/LabRole"}}
            if cmd[:3] == ["aws", "ec2", "describe-vpcs"]:
                return {
                    "Vpcs": [
                        {
                            "VpcId": "vpc-0abc123456789def0",
                            "Tags": [
                                {"Key": "Project", "Value": "SolidaryTech"},
                                {"Key": "Environment", "Value": "Production"},
                            ],
                        }
                    ]
                }
            if cmd[:3] == ["aws", "ec2", "describe-subnets"]:
                return {
                    "Subnets": [
                        {
                            "SubnetId": "subnet-0111",
                            "AvailabilityZone": "us-east-1a",
                            "Tags": [{"Key": "Tier", "Value": "public"}],
                        },
                        {
                            "SubnetId": "subnet-0222",
                            "AvailabilityZone": "us-east-1b",
                            "Tags": [{"Key": "Tier", "Value": "public"}],
                        },
                        {
                            "SubnetId": "subnet-0333",
                            "AvailabilityZone": "us-east-1a",
                            "Tags": [{"Key": "Tier", "Value": "private"}],
                        },
                    ]
                }
            if cmd[:3] == ["aws", "iam", "list-roles"]:
                return {
                    "Roles": [
                        {
                            "RoleName": "LabRole",
                            "Arn": f"arn:aws:iam::{self.ACCOUNT_ID}:role/LabRole",
                            "Path": "/",
                            "AssumeRolePolicyDocument": quote(
                                json.dumps(
                                    {
                                        "Statement": [
                                            {
                                                "Effect": "Allow",
                                                "Principal": {
                                                    "Service": [
                                                        "eks.amazonaws.com",
                                                        "ec2.amazonaws.com",
                                                    ]
                                                },
                                            }
                                        ]
                                    }
                                )
                            ),
                        },
                        {
                            "RoleName": "eksClusterRole",
                            "Arn": f"arn:aws:iam::{self.ACCOUNT_ID}:role/eksClusterRole",
                            "Path": "/",
                            "AssumeRolePolicyDocument": {
                                "Statement": [
                                    {
                                        "Effect": "Allow",
                                        "Principal": {"Service": "eks.amazonaws.com"},
                                    }
                                ]
                            },
                        },
                        {
                            "RoleName": "AWSServiceRoleForAmazonEKS",
                            "Arn": f"arn:aws:iam::{self.ACCOUNT_ID}:role/aws-service-role/eks.amazonaws.com/AWSServiceRoleForAmazonEKS",
                            "Path": "/aws-service-role/eks.amazonaws.com/",
                            "AssumeRolePolicyDocument": {
                                "Statement": [
                                    {
                                        "Effect": "Allow",
                                        "Principal": {"Service": "eks.amazonaws.com"},
                                    }
                                ]
                            },
                        },
                    ]
                }
            raise AssertionError(f"Comando inesperado: {cmd}")

        env_vars, outputs, logs = discover.run_discovery(
            mode="aws-eks",
            region="us-east-1",
            runner=fake_runner,
        )

        self.assertEqual(env_vars["TF_VAR_vpc_id"], "vpc-0abc123456789def0")
        self.assertEqual(env_vars["TF_VAR_subnet_ids"], '["subnet-0111","subnet-0222"]')
        self.assertEqual(
            env_vars["TF_VAR_cluster_role_arn"],
            f"arn:aws:iam::{self.ACCOUNT_ID}:role/eksClusterRole",
        )
        self.assertEqual(
            env_vars["TF_VAR_node_role_arn"],
            f"arn:aws:iam::{self.ACCOUNT_ID}:role/LabRole",
        )
        self.assertNotEqual(
            env_vars["TF_VAR_cluster_role_arn"],
            env_vars["TF_VAR_node_role_arn"],
        )
        self.assertEqual(outputs["cluster_role_name"], "eksClusterRole")
        self.assertEqual(outputs["node_role_name"], "LabRole")
        self.assertTrue(all(self.ACCOUNT_ID not in line for line in logs))

    def test_aws_eks_fails_clearly_with_single_shared_lab_role(self):
        def fake_runner(cmd, *, allow_failure=False):
            if cmd[:3] == ["aws", "sts", "get-caller-identity"]:
                return self._sts_response()
            if cmd[:3] == ["aws", "ec2", "describe-vpcs"]:
                return {"Vpcs": [{"VpcId": "vpc-0abc123456789def0", "Tags": []}]}
            if cmd[:3] == ["aws", "ec2", "describe-subnets"]:
                return {
                    "Subnets": [
                        {"SubnetId": "subnet-0111", "AvailabilityZone": "us-east-1a", "Tags": []},
                        {"SubnetId": "subnet-0222", "AvailabilityZone": "us-east-1b", "Tags": []},
                    ]
                }
            if cmd[:3] == ["aws", "iam", "list-roles"]:
                return None  # Simula list-roles negado -> fallback get-role
            if cmd[:3] == ["aws", "iam", "get-role"]:
                role_name = cmd[cmd.index("--role-name") + 1]
                if role_name == "LabRole":
                    return {
                        "Role": {
                            "RoleName": "LabRole",
                            "Arn": f"arn:aws:iam::{self.ACCOUNT_ID}:role/LabRole",
                            "Path": "/",
                            "AssumeRolePolicyDocument": {
                                "Statement": [
                                    {
                                        "Effect": "Allow",
                                        "Principal": {
                                            "Service": [
                                                "eks.amazonaws.com",
                                                "ec2.amazonaws.com",
                                            ]
                                        },
                                    }
                                ]
                            },
                        }
                    }
                return None
            raise AssertionError(f"Comando inesperado: {cmd}")

        with self.assertRaises(discover.DiscoveryError) as ctx:
            discover.run_discovery(
                mode="aws-eks",
                region="us-east-1",
                runner=fake_runner,
            )

        self.assertIn("dois papéis IAM distintos", str(ctx.exception))
        self.assertIn("LabRole", str(ctx.exception))

    def test_aws_eks_prioritizes_lab_eks_cluster_and_node_roles_over_emr_and_lab_role(self):
        def fake_runner(cmd, *, allow_failure=False):
            if cmd[:3] == ["aws", "sts", "get-caller-identity"]:
                return self._sts_response()
            if cmd[:3] == ["aws", "iam", "get-role"]:
                return {"Role": {"Arn": f"arn:aws:iam::{self.ACCOUNT_ID}:role/LabRole"}}
            if cmd[:3] == ["aws", "ec2", "describe-vpcs"]:
                return {"Vpcs": [{"VpcId": "vpc-0abc123456789def0", "Tags": []}]}
            if cmd[:3] == ["aws", "ec2", "describe-subnets"]:
                return {
                    "Subnets": [
                        {"SubnetId": "subnet-0111", "AvailabilityZone": "us-east-1a", "Tags": [{"Key": "Tier", "Value": "public"}]},
                        {"SubnetId": "subnet-0222", "AvailabilityZone": "us-east-1b", "Tags": [{"Key": "Tier", "Value": "public"}]},
                    ]
                }
            if cmd[:3] == ["aws", "iam", "list-roles"]:
                return {
                    "Roles": [
                        {
                            "RoleName": "EMR_EC2_DefaultRole",
                            "Arn": f"arn:aws:iam::{self.ACCOUNT_ID}:role/EMR_EC2_DefaultRole",
                            "Path": "/",
                            "AssumeRolePolicyDocument": {
                                "Statement": [{"Effect": "Allow", "Principal": {"Service": "ec2.amazonaws.com"}}]
                            },
                        },
                        {
                            "RoleName": "LabRole",
                            "Arn": f"arn:aws:iam::{self.ACCOUNT_ID}:role/LabRole",
                            "Path": "/",
                            "AssumeRolePolicyDocument": {
                                "Statement": [
                                    {"Effect": "Allow", "Principal": {"Service": ["eks.amazonaws.com", "ec2.amazonaws.com"]}}
                                ]
                            },
                        },
                        {
                            "RoleName": "voclabs-LabEksClusterRole-ABC123",
                            "Arn": f"arn:aws:iam::{self.ACCOUNT_ID}:role/voclabs-LabEksClusterRole-ABC123",
                            "Path": "/",
                            "AssumeRolePolicyDocument": {
                                "Statement": [{"Effect": "Allow", "Principal": {"Service": "eks.amazonaws.com"}}]
                            },
                        },
                        {
                            "RoleName": "voclabs-LabEksNodeRole-XYZ789",
                            "Arn": f"arn:aws:iam::{self.ACCOUNT_ID}:role/voclabs-LabEksNodeRole-XYZ789",
                            "Path": "/",
                            "AssumeRolePolicyDocument": {
                                "Statement": [{"Effect": "Allow", "Principal": {"Service": "ec2.amazonaws.com"}}]
                            },
                        },
                    ]
                }
            raise AssertionError(f"Comando inesperado: {cmd}")

        env_vars, outputs, logs = discover.run_discovery(
            mode="aws-eks",
            region="us-east-1",
            runner=fake_runner,
        )

        self.assertEqual(
            env_vars["TF_VAR_cluster_role_arn"],
            f"arn:aws:iam::{self.ACCOUNT_ID}:role/voclabs-LabEksClusterRole-ABC123",
        )
        self.assertEqual(
            env_vars["TF_VAR_node_role_arn"],
            f"arn:aws:iam::{self.ACCOUNT_ID}:role/voclabs-LabEksNodeRole-XYZ789",
        )
        self.assertEqual(outputs["cluster_role_name"], "voclabs-LabEksClusterRole-ABC123")
        self.assertEqual(outputs["node_role_name"], "voclabs-LabEksNodeRole-XYZ789")
        self.assertTrue(all(self.ACCOUNT_ID not in line for line in logs))

    def test_aws_eks_prefers_lab_role_over_emr_ec2_default_role_when_no_eks_node_role(self):
        def fake_runner(cmd, *, allow_failure=False):
            if cmd[:3] == ["aws", "sts", "get-caller-identity"]:
                return self._sts_response()
            if cmd[:3] == ["aws", "iam", "get-role"]:
                return {"Role": {"Arn": f"arn:aws:iam::{self.ACCOUNT_ID}:role/LabRole"}}
            if cmd[:3] == ["aws", "ec2", "describe-vpcs"]:
                return {"Vpcs": [{"VpcId": "vpc-0abc123456789def0", "Tags": []}]}
            if cmd[:3] == ["aws", "ec2", "describe-subnets"]:
                return {
                    "Subnets": [
                        {"SubnetId": "subnet-0111", "AvailabilityZone": "us-east-1a", "Tags": [{"Key": "Tier", "Value": "public"}]},
                        {"SubnetId": "subnet-0222", "AvailabilityZone": "us-east-1b", "Tags": [{"Key": "Tier", "Value": "public"}]},
                    ]
                }
            if cmd[:3] == ["aws", "iam", "list-roles"]:
                return {
                    "Roles": [
                        {
                            "RoleName": "EMR_EC2_DefaultRole",
                            "Arn": f"arn:aws:iam::{self.ACCOUNT_ID}:role/EMR_EC2_DefaultRole",
                            "Path": "/",
                            "AssumeRolePolicyDocument": {
                                "Statement": [{"Effect": "Allow", "Principal": {"Service": "ec2.amazonaws.com"}}]
                            },
                        },
                        {
                            "RoleName": "LabRole",
                            "Arn": f"arn:aws:iam::{self.ACCOUNT_ID}:role/LabRole",
                            "Path": "/",
                            "AssumeRolePolicyDocument": {
                                "Statement": [
                                    {"Effect": "Allow", "Principal": {"Service": ["eks.amazonaws.com", "ec2.amazonaws.com"]}}
                                ]
                            },
                        },
                        {
                            "RoleName": "voclabs-LabEksClusterRole-ABC123",
                            "Arn": f"arn:aws:iam::{self.ACCOUNT_ID}:role/voclabs-LabEksClusterRole-ABC123",
                            "Path": "/",
                            "AssumeRolePolicyDocument": {
                                "Statement": [{"Effect": "Allow", "Principal": {"Service": "eks.amazonaws.com"}}]
                            },
                        },
                    ]
                }
            raise AssertionError(f"Comando inesperado: {cmd}")

        env_vars, outputs, _ = discover.run_discovery(
            mode="aws-eks",
            region="us-east-1",
            runner=fake_runner,
        )

        self.assertEqual(
            env_vars["TF_VAR_cluster_role_arn"],
            f"arn:aws:iam::{self.ACCOUNT_ID}:role/voclabs-LabEksClusterRole-ABC123",
        )
        self.assertEqual(
            env_vars["TF_VAR_node_role_arn"],
            f"arn:aws:iam::{self.ACCOUNT_ID}:role/LabRole",
        )
        self.assertEqual(outputs["node_role_name"], "LabRole")

    def test_eks_bootstrap_discovers_cluster_and_postgres_replica(self):
        def fake_runner(cmd, *, allow_failure=False):
            if cmd[:3] == ["aws", "sts", "get-caller-identity"]:
                return self._sts_response()
            if cmd[:3] == ["aws", "iam", "get-role"]:
                return None
            if cmd[:3] == ["aws", "eks", "list-clusters"]:
                return {"clusters": ["solidarytech-eks-primary"]}
            if cmd[:3] == ["aws", "eks", "describe-cluster"]:
                return {
                    "cluster": {
                        "name": "solidarytech-eks-primary",
                        "status": "ACTIVE",
                        "endpoint": "https://example.eks.us-east-1.amazonaws.com",
                        "tags": {"Project": "SolidaryTech"},
                    }
                }
            if cmd[:3] == ["aws", "ec2", "describe-instances"]:
                return {
                    "Reservations": [
                        {
                            "Instances": [
                                {
                                    "InstanceId": "i-0123456789abcdef0",
                                    "PrivateIpAddress": "10.20.1.25",
                                    "PublicIpAddress": "203.0.113.10",
                                    "Tags": [
                                        {"Key": "Project", "Value": "SolidaryTech"},
                                        {"Key": "Role", "Value": "PostgreSQL-15-Logical-Replica"},
                                    ],
                                }
                            ]
                        }
                    ]
                }
            raise AssertionError(f"Comando inesperado: {cmd}")

        env_vars, outputs, logs = discover.run_discovery(
            mode="eks-bootstrap",
            region="us-east-1",
            runner=fake_runner,
        )

        self.assertEqual(env_vars["EKS_CLUSTER_NAME"], "solidarytech-eks-primary")
        self.assertEqual(env_vars["AWS_POSTGRES_REPLICA_PRIVATE_IP"], "10.20.1.25")
        self.assertEqual(env_vars["AWS_POSTGRES_REPLICA_HOST"], "10.20.1.25")
        self.assertEqual(env_vars["AWS_POSTGRES_REPLICA_PUBLIC_IP"], "203.0.113.10")
        self.assertEqual(env_vars["AWS_POSTGRES_REPLICA_INSTANCE_ID"], "i-0123456789abcdef0")
        self.assertEqual(outputs["postgres_replica_private_ip"], "10.20.1.25")
        self.assertEqual(outputs["postgres_replica_instance_id"], "i-0123456789abcdef0")
        self.assertTrue(all(self.ACCOUNT_ID not in line for line in logs))

    def test_eks_bootstrap_discovers_stopped_postgres_replica_with_sg_and_vpc(self):
        def fake_runner(cmd, *, allow_failure=False):
            if cmd[:3] == ["aws", "sts", "get-caller-identity"]:
                return self._sts_response()
            if cmd[:3] == ["aws", "iam", "get-role"]:
                return None
            if cmd[:3] == ["aws", "eks", "list-clusters"]:
                return {"clusters": ["solidarytech-eks-primary"]}
            if cmd[:3] == ["aws", "eks", "describe-cluster"]:
                return {
                    "cluster": {
                        "name": "solidarytech-eks-primary",
                        "status": "ACTIVE",
                        "endpoint": "https://example.eks.us-east-1.amazonaws.com",
                        "tags": {"Project": "SolidaryTech"},
                    }
                }
            if cmd[:3] == ["aws", "ec2", "describe-instances"]:
                return {
                    "Reservations": [
                        {
                            "Instances": [
                                {
                                    "InstanceId": "i-0stoppedreplica001",
                                    "State": {"Name": "stopped"},
                                    "PrivateIpAddress": "10.20.1.40",
                                    "VpcId": "vpc-0data123",
                                    "SecurityGroups": [{"GroupId": "sg-0pgreplica"}],
                                    "Tags": [
                                        {"Key": "Project", "Value": "SolidaryTech"},
                                        {"Key": "Name", "Value": "solidarytech-aws-pg-replica"},
                                    ],
                                }
                            ]
                        }
                    ]
                }
            if cmd[:3] == ["aws", "ec2", "describe-vpcs"]:
                return {
                    "Vpcs": [
                        {
                            "VpcId": "vpc-0data123",
                            "State": "available",
                            "CidrBlock": "10.20.0.0/16",
                        }
                    ]
                }
            raise AssertionError(f"Comando inesperado: {cmd}")

        env_vars, outputs, logs = discover.run_discovery(
            mode="eks-bootstrap",
            region="us-east-1",
            runner=fake_runner,
        )

        self.assertEqual(env_vars["AWS_POSTGRES_REPLICA_STATE"], "stopped")
        self.assertEqual(env_vars["AWS_POSTGRES_REPLICA_SG_ID"], "sg-0pgreplica")
        self.assertEqual(env_vars["AWS_POSTGRES_REPLICA_VPC_ID"], "vpc-0data123")
        self.assertEqual(outputs["postgres_replica_state"], "stopped")
        self.assertTrue(all(self.ACCOUNT_ID not in line for line in logs))

    def test_discover_postgres_replica_prioritizes_newest_running_in_active_vpc(self):
        def fake_runner(cmd, *, allow_failure=False):
            if cmd[:3] == ["aws", "sts", "get-caller-identity"]:
                return self._sts_response()
            if cmd[:3] == ["aws", "iam", "get-role"]:
                return None
            if cmd[:3] == ["aws", "eks", "list-clusters"]:
                return {"clusters": ["solidarytech-eks-primary"]}
            if cmd[:3] == ["aws", "eks", "describe-cluster"]:
                return {
                    "cluster": {
                        "name": "solidarytech-eks-primary",
                        "status": "ACTIVE",
                        "endpoint": "https://example.eks.us-east-1.amazonaws.com",
                        "resourcesVpcConfig": {"vpcId": "vpc-0active999"},
                        "tags": {"Project": "SolidaryTech"},
                    }
                }
            if cmd[:3] == ["aws", "ec2", "describe-instances"]:
                return {
                    "Reservations": [
                        {
                            "Instances": [
                                {
                                    "InstanceId": "i-0terminatedold",
                                    "State": {"Name": "terminated"},
                                    "LaunchTime": "2026-12-13T21:00:00+00:00",
                                    "PrivateIpAddress": "10.20.1.99",
                                    "VpcId": "vpc-0active999",
                                    "Tags": [
                                        {"Key": "Project", "Value": "SolidaryTech"},
                                        {"Key": "Role", "Value": "PostgreSQL-15-Logical-Replica"},
                                    ],
                                },
                                {
                                    "InstanceId": "i-0stoppednewer",
                                    "State": {"Name": "stopped"},
                                    "LaunchTime": "2026-12-13T20:30:00+00:00",
                                    "PrivateIpAddress": "10.20.1.88",
                                    "VpcId": "vpc-0active999",
                                    "Tags": [
                                        {"Key": "Project", "Value": "SolidaryTech"},
                                        {"Key": "Role", "Value": "PostgreSQL-15-Logical-Replica"},
                                    ],
                                },
                                {
                                    "InstanceId": "i-0runningold",
                                    "State": {"Name": "running"},
                                    "LaunchTime": "2026-12-12T10:00:00Z",
                                    "PrivateIpAddress": "10.20.1.10",
                                    "VpcId": "vpc-0active999",
                                    "Tags": [
                                        {"Key": "Project", "Value": "SolidaryTech"},
                                        {"Key": "Role", "Value": "PostgreSQL-15-Logical-Replica"},
                                    ],
                                },
                                {
                                    "InstanceId": "i-0runningnewest",
                                    "State": {"Name": "running"},
                                    "LaunchTime": "2026-12-13T19:45:00Z",
                                    "PrivateIpAddress": "10.20.1.55",
                                    "VpcId": "vpc-0active999",
                                    "Tags": [
                                        {"Key": "Project", "Value": "SolidaryTech"},
                                        {"Key": "Role", "Value": "PostgreSQL-15-Logical-Replica"},
                                    ],
                                },
                                {
                                    "InstanceId": "i-0runningothervpc",
                                    "State": {"Name": "running"},
                                    "LaunchTime": "2026-12-13T22:00:00Z",
                                    "PrivateIpAddress": "10.99.1.55",
                                    "VpcId": "vpc-0stale000",
                                    "Tags": [
                                        {"Key": "Project", "Value": "SolidaryTech"},
                                        {"Key": "Role", "Value": "PostgreSQL-15-Logical-Replica"},
                                    ],
                                },
                            ]
                        }
                    ]
                }
            if cmd[:3] == ["aws", "ec2", "describe-vpcs"]:
                return {
                    "Vpcs": [
                        {
                            "VpcId": "vpc-0active999",
                            "State": "available",
                            "CidrBlock": "10.20.0.0/16",
                        }
                    ]
                }
            raise AssertionError(f"Comando inesperado: {cmd}")

        env_vars, outputs, _ = discover.run_discovery(
            mode="eks-bootstrap",
            region="us-east-1",
            runner=fake_runner,
        )
        self.assertEqual(env_vars["AWS_POSTGRES_REPLICA_INSTANCE_ID"], "i-0runningnewest")
        self.assertEqual(env_vars["AWS_POSTGRES_REPLICA_PRIVATE_IP"], "10.20.1.55")
        self.assertEqual(outputs["postgres_replica_private_ip"], "10.20.1.55")

    def test_discover_postgres_replica_rejects_ip_outside_active_vpc_cidr(self):
        def fake_runner(cmd, *, allow_failure=False):
            if cmd[:3] == ["aws", "ec2", "describe-instances"]:
                return {
                    "Reservations": [
                        {
                            "Instances": [
                                {
                                    "InstanceId": "i-0badip001",
                                    "State": {"Name": "running"},
                                    "LaunchTime": "2026-12-13T19:45:00Z",
                                    "PrivateIpAddress": "10.99.5.12",
                                    "VpcId": "vpc-0active999",
                                    "Tags": [
                                        {"Key": "Project", "Value": "SolidaryTech"},
                                        {"Key": "Role", "Value": "PostgreSQL-15-Logical-Replica"},
                                    ],
                                }
                            ]
                        }
                    ]
                }
            if cmd[:3] == ["aws", "ec2", "describe-vpcs"]:
                return {
                    "Vpcs": [
                        {
                            "VpcId": "vpc-0active999",
                            "State": "available",
                            "CidrBlock": "10.20.0.0/16",
                        }
                    ]
                }
            raise AssertionError(f"Comando inesperado: {cmd}")

        with self.assertRaises(discover.DiscoveryError) as ctx:
            discover.discover_postgres_replica(
                "us-east-1",
                runner=fake_runner,
                expected_vpc_id="vpc-0active999",
            )
        self.assertIn("não pertence aos CIDRs ativos", str(ctx.exception))


if __name__ == "__main__":
    unittest.main(verbosity=2)
