output "vpc_id" {
  description = "ID da VPC criada para a camada de dados AWS"
  value       = aws_vpc.data.id
}

output "subnet_id" {
  description = "ID da sub-rede da réplica PostgreSQL"
  value       = aws_subnet.pg_replica.id
}

output "security_group_id" {
  description = "ID do Security Group restrito para TCP/5432"
  value       = aws_security_group.pg_replica.id
}

output "instance_id" {
  description = "ID da instância EC2 que executa o PostgreSQL 15"
  value       = aws_instance.pg_replica.id
}

output "private_ip" {
  description = "Endereço IP privado da réplica PostgreSQL na VPC AWS"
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
