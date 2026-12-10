data "oci_identity_availability_domains" "ads" {
  compartment_id = var.compartment_ocid
}

data "oci_containerengine_node_pool_option" "oke_options" {
  node_pool_option_id = oci_containerengine_cluster.main.id
  compartment_id      = var.compartment_ocid
}

locals {
  # Remove o prefixo 'v' (ex: v1.36.4 -> 1.36.4) para casar exatamente com o nome da imagem OKE
  k8s_clean_version = trimprefix(var.kubernetes_version, "v")
  worker_shape      = var.enable_x86_fallback ? var.fallback_worker_shape : var.node_shape
  worker_ocpus      = var.enable_x86_fallback ? var.fallback_worker_ocpus : var.node_ocpus
  worker_memory_gb  = var.enable_x86_fallback ? var.fallback_worker_memory_gb : var.node_memory_in_gbs
  worker_arch       = startswith(local.worker_shape, "VM.Standard.A1.") ? "aarch64" : "x86_64"
  capacity_mode     = local.worker_arch == "aarch64" ? "primary-arm64-free" : "fallback-x86-ondemand"

  # A1 usa o sufixo aarch64; imagens x86 do OKE não incluem esse segmento.
  worker_images = [
    for s in data.oci_containerengine_node_pool_option.oke_options.sources : s.image_id
    if length(regexall("Oracle-Linux-8\\.10-.*-OKE-${local.k8s_clean_version}-", s.source_name)) > 0 &&
    (local.worker_arch == "aarch64"
      ? length(regexall("Oracle-Linux-8\\.10-aarch64-", s.source_name)) > 0
    : length(regexall("Oracle-Linux-8\\.10-aarch64-", s.source_name)) == 0)
  ]

  worker_tags = merge(var.tags, {
    CapacityMode = local.capacity_mode
  })
}

resource "oci_containerengine_node_pool" "arm64_pool" {
  cluster_id         = oci_containerengine_cluster.main.id
  compartment_id     = var.compartment_ocid
  kubernetes_version = var.kubernetes_version
  name               = "solidarytech-${local.worker_arch}-pool"
  node_shape         = local.worker_shape

  node_shape_config {
    ocpus         = local.worker_ocpus
    memory_in_gbs = local.worker_memory_gb
  }

  node_source_details {
    source_type             = "IMAGE"
    image_id                = local.worker_images[0]
    boot_volume_size_in_gbs = 50
  }

  lifecycle {
    precondition {
      condition     = length(local.worker_images) > 0
      error_message = "Não há imagem OKE Oracle Linux 8.10 ${local.worker_arch} para Kubernetes ${local.k8s_clean_version}."
    }
  }

  node_config_details {
    size = var.node_count

    dynamic "placement_configs" {
      for_each = data.oci_identity_availability_domains.ads.availability_domains
      content {
        availability_domain = placement_configs.value.name
        subnet_id           = var.private_oke_subnet_id
        fault_domains       = length(var.fault_domains) > 0 ? var.fault_domains : null
      }
    }

    freeform_tags = local.worker_tags
  }

  initial_node_labels {
    key   = "arch"
    value = local.worker_arch
  }

  freeform_tags = local.worker_tags
}