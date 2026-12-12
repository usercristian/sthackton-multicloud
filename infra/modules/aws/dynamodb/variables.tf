variable "table_name" {
  description = "Nome da tabela DynamoDB utilizada pelo volunteer-service"
  type        = string
  default     = "solidarytech-volunteers"

  validation {
    condition     = length(trimspace(var.table_name)) >= 3
    error_message = "table_name deve ter pelo menos 3 caracteres."
  }
}

variable "hash_key" {
  description = "Chave de partição (HASH) da tabela DynamoDB"
  type        = string
  default     = "volunteer_id"
}

variable "billing_mode" {
  description = "Modo de cobrança da tabela DynamoDB (PAY_PER_REQUEST recomendado para FinOps)"
  type        = string
  default     = "PAY_PER_REQUEST"

  validation {
    condition     = contains(["PAY_PER_REQUEST", "PROVISIONED"], var.billing_mode)
    error_message = "billing_mode deve ser PAY_PER_REQUEST ou PROVISIONED."
  }
}

variable "enable_pitr" {
  description = "Habilita Point-in-Time Recovery (PITR) na tabela DynamoDB"
  type        = bool
  default     = true
}

variable "enable_deletion_protection" {
  description = "Habilita proteção contra exclusão acidental da tabela (mantenha false para laboratórios efêmeros)"
  type        = bool
  default     = false
}

variable "tags" {
  description = "Mapa de tags FinOps obrigatórias (Project, Environment, CostCenter)"
  type        = map(string)

  validation {
    condition = (
      lookup(var.tags, "Project", "") == "SolidaryTech" &&
      lookup(var.tags, "Environment", "") == "Production" &&
      lookup(var.tags, "CostCenter", "") == "NGO-Core"
    )
    error_message = "tags deve conter Project=SolidaryTech, Environment=Production e CostCenter=NGO-Core."
  }
}
