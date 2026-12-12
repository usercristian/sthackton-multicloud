output "vpc_id" {
  description = "ID da VPC criada para a camada de dados AWS e acoplamento explícito com aws-eks"
  value       = aws_vpc.data.id
}

output "public_subnet_ids" {
  description = "Lista de IDs das sub-redes públicas em múltiplas AZs para acoplamento com aws-eks e Load Balancers"
  value       = aws_subnet.public[*].id
}

output "private_subnet_ids" {
  description = "Lista de IDs das sub-redes privadas em múltiplas AZs para acoplamento com workloads internos"
  value       = aws_subnet.private[*].id
}

output "subnet_id" {
  description = "ID da sub-rede primária onde a réplica PostgreSQL 15 está alocada"
  value       = aws_subnet.public[0].id
}

output "security_group_id" {
  description = "ID do Security Group restrito para TCP/5432"
  value       = aws_security_group.pg_replica.id
}

output "instance_id" {
  description = "ID da instância EC2 que executa o PostgreSQL 15"
  value       = aws_instance.pg_replica.id
}

output "postgres_replica_private_ip" {
  description = "Endereço IP privado da réplica PostgreSQL 15 na VPC AWS"
  value       = aws_instance.pg_replica.private_ip
}

output "private_ip" {
  description = "Alias do endereço IP privado da réplica PostgreSQL na VPC AWS"
  value       = aws_instance.pg_replica.private_ip
}

output "ebs_data_volume_id" {
  description = "ID do volume EBS GP3 dedicado aos dados PostgreSQL"
  value       = aws_ebs_volume.pg_data.id
}

output "availability_zone" {
  description = "Zona de disponibilidade onde a instância e o volume EBS foram alocados"
  value       = aws_instance.pg_replica.availability_zone
}

output "lab_role_arn" {
  description = "ARN da LabRole reutilizada pela camada de dados AWS"
  value       = var.lab_role_arn
}
