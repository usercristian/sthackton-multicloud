locals {
  finops_tags = {
    Project     = "SolidaryTech"
    Environment = "Production"
    CostCenter  = "NGO-Core"
    ManagedBy   = "Terraform-AWS"
  }
}

module "dynamodb" {
  source = "../../modules/aws/dynamodb"

  table_name  = var.dynamodb_table_name
  enable_pitr = var.enable_dynamodb_pitr
  tags        = local.finops_tags
}

module "postgres_replica" {
  source = "../../modules/aws/postgres-replica"

  aws_region                = var.aws_region
  vpc_cidr                  = var.vpc_cidr
  subnet_cidr               = var.subnet_cidr
  oci_authorized_cidrs      = var.oci_authorized_cidrs
  lab_role_arn              = var.lab_role_arn
  lab_instance_profile_name = var.lab_instance_profile_name
  instance_type             = var.replica_instance_type
  ami_id                    = var.replica_ami_id
  data_volume_size_gb       = var.replica_data_volume_size_gb
  oci_primary_pg_host       = var.oci_primary_pg_host
  oci_primary_pg_port       = var.oci_primary_pg_port
  oci_primary_pg_user       = var.oci_primary_pg_user
  oci_primary_pg_sslmode    = var.oci_primary_pg_sslmode
  replication_secret_arn    = var.replication_secret_arn
  tags                      = local.finops_tags
}
