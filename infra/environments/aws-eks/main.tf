locals {
  finops_tags = {
    Project     = "SolidaryTech"
    Environment = "Production"
    CostCenter  = "NGO-Core"
    ManagedBy   = "Terraform-AWS"
    Layer       = "aws-eks"
  }
}

module "eks" {
  source = "../../modules/aws/eks"

  cluster_name        = var.cluster_name
  kubernetes_version  = var.kubernetes_version
  vpc_id              = var.vpc_id
  subnet_ids          = var.subnet_ids
  cluster_role_arn    = var.cluster_role_arn
  node_role_arn       = var.node_role_arn
  public_access_cidrs = var.public_access_cidrs
  node_instance_types = var.node_instance_types
  node_desired_size   = var.node_desired_size
  node_min_size       = var.node_min_size
  node_max_size       = var.node_max_size
  node_disk_size_gb   = var.node_disk_size_gb
  tags                = local.finops_tags
}
