locals {
  finops_tags = {
    Project     = "SolidaryTech"
    Environment = "Production"
    CostCenter  = "NGO-Core"
    ManagedBy   = "Terraform-OCI"
    Layer       = "oci-k8s"
  }
}

module "oke" {
  source = "../../modules/oci/oke"

  compartment_ocid          = var.compartment_ocid
  vcn_id                    = var.vcn_id
  public_lb_subnet_id       = var.lb_subnet_id
  private_oke_subnet_id     = var.oke_subnet_id
  worker_shape              = var.worker_shape
  enable_x86_fallback       = var.enable_x86_fallback
  fallback_worker_shape     = var.fallback_worker_shape
  fallback_worker_ocpus     = var.fallback_worker_ocpus
  fallback_worker_memory_gb = var.fallback_worker_memory_gb
  node_count                = var.oke_node_count
  worker_ocpus              = var.worker_ocpus
  worker_memory_gb          = var.worker_memory_gb
  fault_domains             = var.oke_fault_domains
  tags                      = local.finops_tags
}
