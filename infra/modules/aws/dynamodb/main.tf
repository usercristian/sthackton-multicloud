resource "aws_dynamodb_table" "volunteers" {
  name                        = var.table_name
  billing_mode                = var.billing_mode
  hash_key                    = var.hash_key
  deletion_protection_enabled = var.enable_deletion_protection

  attribute {
    name = var.hash_key
    type = "S"
  }

  point_in_time_recovery {
    enabled = var.enable_pitr
  }

  # Utiliza criptografia gerenciada padrão da AWS sem criar políticas ou chaves KMS customizadas
  # (compatível com restrições IAM do AWS Academy Learner Lab).
  server_side_encryption {
    enabled = true
  }

  tags = merge(var.tags, {
    Name = var.table_name
  })
}
