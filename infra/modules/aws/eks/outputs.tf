output "cluster_name" {
  description = "Nome do cluster Amazon EKS provisionado"
  value       = aws_eks_cluster.main.name
}

output "cluster_arn" {
  description = "ARN do cluster Amazon EKS provisionado"
  value       = aws_eks_cluster.main.arn
}

output "cluster_endpoint" {
  description = "Endpoint público da API Kubernetes do cluster EKS"
  value       = aws_eks_cluster.main.endpoint
}

output "cluster_version" {
  description = "Versão Kubernetes ativa no cluster EKS"
  value       = aws_eks_cluster.main.version
}

output "cluster_security_group_id" {
  description = "Security Group gerenciado criado automaticamente para o cluster EKS"
  value       = aws_eks_cluster.main.vpc_config[0].cluster_security_group_id
}

output "node_group_arn" {
  description = "ARN do EKS Managed Node Group"
  value       = aws_eks_node_group.workers.arn
}

output "node_group_status" {
  description = "Estado atual do EKS Managed Node Group"
  value       = aws_eks_node_group.workers.status
}

output "vpc_id" {
  description = "ID da VPC reutilizada a partir de aws-data"
  value       = var.vpc_id
}

output "subnet_ids" {
  description = "IDs das sub-redes utilizadas pelo EKS"
  value       = var.subnet_ids
}
