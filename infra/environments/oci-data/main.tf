locals {
  finops_tags = {
    Project     = "SolidaryTech"
    Environment = "Production"
    CostCenter  = "NGO-Core"
    ManagedBy   = "Terraform-OCI"
    Layer       = "oci-data"
  }
}

module "network" {
  source = "../../modules/oci/network"

  compartment_ocid    = var.compartment_ocid
  admin_allowed_cidrs = var.oke_admin_allowed_cidrs
  tags                = local.finops_tags
}

module "postgres" {
  source = "../../modules/oci/postgres"

  compartment_ocid     = var.compartment_ocid
  private_db_subnet_id = module.network.private_db_subnet_id
  db_secret_id         = var.db_secret_id
  tags                 = local.finops_tags
}
