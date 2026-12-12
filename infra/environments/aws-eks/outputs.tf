output "cluster_name" {
  description = "Nome do cluster Amazon EKS"
  value       = module.eks.cluster_name
}

output "cluster_arn" {
  description = "ARN do cluster Amazon EKS"
  value       = module.eks.cluster_arn
}

output "cluster_endpoint" {
  description = "Endpoint público da API Kubernetes do cluster EKS"
  value       = module.eks.cluster_endpoint
}

output "cluster_version" {
  description = "Versão Kubernetes do cluster EKS"
  value       = module.eks.cluster_version
}

output "cluster_security_group_id" {
  description = "Security Group do cluster EKS"
  value       = module.eks.cluster_security_group_id
}

output "node_group_arn" {
  description = "ARN do EKS Managed Node Group"
  value       = module.eks.node_group_arn
}

output "vpc_id" {
  description = "ID da VPC acoplada explicitamente"
  value       = module.eks.vpc_id
}

output "subnet_ids" {
  description = "IDs das sub-redes acopladas explicitamente"
  value       = module.eks.subnet_ids
}
