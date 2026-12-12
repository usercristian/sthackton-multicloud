output "table_name" {
  description = "Nome da tabela DynamoDB provisionada"
  value       = aws_dynamodb_table.volunteers.name
}

output "table_arn" {
  description = "ARN da tabela DynamoDB provisionada"
  value       = aws_dynamodb_table.volunteers.arn
}

output "table_id" {
  description = "Identificador da tabela DynamoDB"
  value       = aws_dynamodb_table.volunteers.id
}

output "pitr_enabled" {
  description = "Indica se o Point-in-Time Recovery (PITR) está habilitado"
  value       = var.enable_pitr
}
