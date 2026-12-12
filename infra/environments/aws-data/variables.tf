variable "aws_region" {
  description = "Região AWS da camada de dados (DynamoDB e réplica lógica PostgreSQL 15)"
  type        = string
  default     = "us-east-1"
}

variable "lab_role_arn" {
  description = "ARN da IAM Role pré-existente do AWS Academy Learner Lab (LabRole)"
  type        = string

  validation {
    condition     = can(regex("^arn:aws:iam::[0-9]{12}:role/.+$", var.lab_role_arn))
    error_message = "lab_role_arn deve ser um ARN válido de IAM Role AWS (ex: arn:aws:iam::<account-id>:role/LabRole)."
  }
}

variable "lab_instance_profile_name" {
  description = "Nome do Instance Profile pré-existente da LabRole no AWS Academy Learner Lab"
  type        = string
  default     = "LabInstanceProfile"
}

variable "vpc_cidr" {
  description = "Bloco CIDR da VPC AWS compartilhada entre aws-data e aws-eks"
  type        = string
  default     = "10.20.0.0/16"
}

variable "public_subnet_cidrs" {
  description = "CIDRs das sub-redes públicas em pelo menos 2 Availability Zones (ex.: us-east-1a e us-east-1b)"
  type        = list(string)
  default     = ["10.20.1.0/24", "10.20.2.0/24"]
}

variable "private_subnet_cidrs" {
  description = "CIDRs das sub-redes privadas em pelo menos 2 Availability Zones (ex.: us-east-1a e us-east-1b)"
  type        = list(string)
  default     = ["10.20.11.0/24", "10.20.12.0/24"]
}

variable "availability_zones" {
  description = "Lista opcional de Availability Zones (mínimo 2 quando informada)"
  type        = list(string)
  default     = []
}

variable "eks_allowed_cidrs" {
  description = "CIDRs adicionais opcionais do EKS autorizados em TCP/5432 na réplica PostgreSQL"
  type        = list(string)
  default     = []
}

variable "oci_authorized_cidrs" {
  description = "CIDRs autorizados da OCI para replicação lógica PostgreSQL na porta TCP/5432"
  type        = list(string)

  validation {
    condition = (
      length(var.oci_authorized_cidrs) > 0 &&
      alltrue([for cidr in var.oci_authorized_cidrs : can(cidrnetmask(cidr)) && cidr != "0.0.0.0/0"])
    )
    error_message = "oci_authorized_cidrs deve conter ao menos um CIDR IPv4 válido e nunca pode incluir 0.0.0.0/0."
  }
}

variable "oci_primary_pg_host" {
  description = "Endereço IP ou hostname do PostgreSQL primário da OCI"
  type        = string
  default     = ""
}

variable "oci_primary_pg_port" {
  description = "Porta TCP do PostgreSQL primário da OCI"
  type        = number
  default     = 5432
}

variable "oci_primary_pg_user" {
  description = "Usuário de replicação lógica no PostgreSQL primário da OCI"
  type        = string
  default     = "solidaryrepl"
}

variable "oci_primary_pg_sslmode" {
  description = "Modo SSL/TLS da subscription lógica PostgreSQL"
  type        = string
  default     = "require"
}

variable "replication_secret_arn" {
  description = "ARN opcional no AWS Secrets Manager com a senha do usuário de replicação"
  type        = string
  default     = ""
}

variable "replica_instance_type" {
  description = "Tipo da instância EC2 da réplica PostgreSQL 15"
  type        = string
  default     = "t3.small"
}

variable "replica_ami_id" {
  description = "AMI opcional Ubuntu 22.04 LTS; quando vazia, seleciona a imagem oficial mais recente"
  type        = string
  default     = ""
}

variable "replica_data_volume_size_gb" {
  description = "Tamanho em GB do volume EBS GP3 de dados do PostgreSQL 15"
  type        = number
  default     = 30
}

variable "dynamodb_table_name" {
  description = "Nome da tabela DynamoDB do volunteer-service"
  type        = string
  default     = "solidarytech-volunteers"
}

variable "enable_dynamodb_pitr" {
  description = "Habilita Point-in-Time Recovery (PITR) na tabela DynamoDB"
  type        = bool
  default     = true
}
