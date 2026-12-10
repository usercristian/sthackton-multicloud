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
  worker_arch = contains([
    "VM.Standard.A1.Flex",
    "VM.Standard.A2.Flex",
  ], local.worker_shape) ? "aarch64" : "x86_64"
  capacity_mode = local.worker_shape == "VM.Standard.A1.Flex" ? "primary-arm64-free" : (
    local.worker_arch == "aarch64" ? "primary-arm64-ondemand" : "fallback-x86-ondemand"
  )

  worker_image_sources = [
    for s in data.oci_containerengine_node_pool_option.oke_options.sources : s
    if s.source_type == "IMAGE" &&
    can(regex("-OKE-${replace(local.k8s_clean_version, ".", "\\.")}-", s.source_name)) &&
    can(regex("Oracle-Linux-8", s.source_name)) &&
    !can(regex("GPU", s.source_name)) &&
    (local.worker_arch == "aarch64"
      ? can(regex("aarch64", s.source_name))
    : !can(regex("aarch64", s.source_name)))
  ]
  worker_image_names = reverse(sort([
    for s in local.worker_image_sources : s.source_name
  ]))
  worker_images = [
    for source_name in local.worker_image_names :
    one([for s in local.worker_image_sources : s.image_id if s.source_name == source_name])
  ]
  worker_image_source_name = local.worker_image_names[0]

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
      error_message = "Não há imagem OKE Oracle Linux 8 ${local.worker_arch} para Kubernetes ${local.k8s_clean_version}."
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