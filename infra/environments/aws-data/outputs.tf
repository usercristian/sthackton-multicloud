output "dynamodb_table_name" {
  description = "Nome da tabela DynamoDB provisionada"
  value       = module.dynamodb.table_name
}

output "dynamodb_table_arn" {
  description = "ARN da tabela DynamoDB provisionada"
  value       = module.dynamodb.table_arn
}

output "dynamodb_pitr_enabled" {
  description = "Indica se PITR está habilitado na tabela DynamoDB"
  value       = module.dynamodb.pitr_enabled
}

output "vpc_id" {
  description = "ID da VPC AWS da camada de dados para acoplamento explícito com aws-eks"
  value       = module.postgres_replica.vpc_id
}

output "public_subnet_ids" {
  description = "IDs das sub-redes públicas em múltiplas AZs para acoplamento explícito com aws-eks"
  value       = module.postgres_replica.public_subnet_ids
}

output "private_subnet_ids" {
  description = "IDs das sub-redes privadas em múltiplas AZs para acoplamento explícito com workloads internos"
  value       = module.postgres_replica.private_subnet_ids
}

output "replica_subnet_id" {
  description = "ID da sub-rede primária da réplica PostgreSQL"
  value       = module.postgres_replica.subnet_id
}

output "replica_security_group_id" {
  description = "ID do Security Group da réplica PostgreSQL"
  value       = module.postgres_replica.security_group_id
}

output "replica_instance_id" {
  description = "ID da instância EC2 da réplica PostgreSQL 15"
  value       = module.postgres_replica.instance_id
}

output "postgres_replica_private_ip" {
  description = "IP privado oficial da réplica PostgreSQL 15 na VPC AWS"
  value       = module.postgres_replica.postgres_replica_private_ip
}

output "replica_private_ip" {
  description = "Alias do IP privado da réplica PostgreSQL 15"
  value       = module.postgres_replica.private_ip
}

output "replica_ebs_data_volume_id" {
  description = "ID do volume EBS GP3 de dados PostgreSQL"
  value       = module.postgres_replica.ebs_data_volume_id
}

output "lab_role_arn" {
  description = "ARN da LabRole reutilizada sem criação de roles IAM customizadas"
  value       = module.postgres_replica.lab_role_arn
}
