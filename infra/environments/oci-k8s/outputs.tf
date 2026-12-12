output "oke_cluster_id" {
  description = "OCID do cluster OKE"
  value       = module.oke.cluster_id
}

output "oke_cluster_endpoint" {
  description = "Endpoint público da API do Kubernetes"
  value       = module.oke.cluster_endpoint
}

output "oke_node_shape" {
  description = "Shape usado pelos Worker Nodes do OKE"
  value       = module.oke.node_shape
}

output "oke_node_image_source_name" {
  description = "Nome da imagem OKE selecionada para os Worker Nodes"
  value       = module.oke.node_image_source_name
}

output "ocir_repositories" {
  description = "Nomes dos repositórios OCIR legados mantidos fora do Terraform State"
  value       = module.oke.ocir_repositories
}
