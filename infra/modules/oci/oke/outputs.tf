output "cluster_id" {
  description = "OCID do cluster OKE"
  value       = oci_containerengine_cluster.main.id
}

output "cluster_endpoint" {
  description = "Endpoint público da API do Kubernetes"
  value       = oci_containerengine_cluster.main.endpoints[0].kubernetes
}

output "node_pool_id" {
  description = "OCID do Node Pool de Worker Nodes"
  value       = oci_containerengine_node_pool.arm64_pool.id
}

output "node_shape" {
  description = "Shape usado pelos Worker Nodes do OKE"
  value       = local.worker_shape
}

output "node_image_source_name" {
  description = "Nome da imagem OKE selecionada para os Worker Nodes"
  value       = local.worker_image_source_name
}

output "ocir_repositories" {
  description = "Nomes dos repositórios OCIR mantidos fora do Terraform State"
  value = {
    "donation-service"  = "solidarytech/donation-service"
    "ngo-service"       = "solidarytech/ngo-service"
    "volunteer-service" = "solidarytech/volunteer-service"
  }
}