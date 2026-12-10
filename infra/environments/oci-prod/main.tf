locals {
  finops_tags = {
    Project     = "Solidary Tech"
    Environment = "Production"
    CostCenter  = "NGO-Core"
    ManagedBy   = "Terraform-OCI"
  }
}

module "network" {
  source = "../../modules/oci/network"

  compartment_ocid    = var.compartment_ocid
  admin_allowed_cidrs = var.oke_admin_allowed_cidrs
  tags                = local.finops_tags
}

module "oke" {
  source = "../../modules/oci/oke"

  compartment_ocid          = var.compartment_ocid
  vcn_id                    = module.network.vcn_id
  public_lb_subnet_id       = module.network.public_lb_subnet_id
  private_oke_subnet_id     = module.network.private_oke_subnet_id
  node_shape                = var.oke_node_shape
  enable_x86_fallback       = var.enable_x86_fallback
  fallback_worker_shape     = var.fallback_worker_shape
  fallback_worker_ocpus     = var.fallback_worker_ocpus
  fallback_worker_memory_gb = var.fallback_worker_memory_gb
  node_count                = var.oke_node_count
  node_ocpus                = var.oke_node_ocpus
  node_memory_in_gbs        = var.oke_node_memory_in_gbs
  fault_domains             = var.oke_fault_domains
  tags                      = local.finops_tags
}

module "postgres" {
  source = "../../modules/oci/postgres"

  compartment_ocid     = var.compartment_ocid
  private_db_subnet_id = module.network.private_db_subnet_id
  db_secret_id         = var.db_secret_id
  tags                 = local.finops_tags
}
