variable "aws_region" {
  description = "Região AWS onde a réplica PostgreSQL será provisionada"
  type        = string
  default     = "us-east-1"
}

variable "vpc_cidr" {
  description = "Bloco CIDR da VPC dedicada à camada de dados na AWS"
  type        = string
  default     = "10.20.0.0/16"

  validation {
    condition     = can(cidrnetmask(var.vpc_cidr))
    error_message = "vpc_cidr deve ser um bloco CIDR IPv4 válido."
  }
}

variable "subnet_cidr" {
  description = "Bloco CIDR da sub-rede da réplica PostgreSQL na AWS"
  type        = string
  default     = "10.20.1.0/24"

  validation {
    condition     = can(cidrnetmask(var.subnet_cidr))
    error_message = "subnet_cidr deve ser um bloco CIDR IPv4 válido."
  }
}

variable "availability_zone" {
  description = "Zona de disponibilidade opcional (quando vazia, utiliza a primeira AZ disponível da região)"
  type        = string
  default     = ""
}

variable "oci_authorized_cidrs" {
  description = "Lista de CIDRs autorizados da OCI (NAT Gateway ou túnel VPN/FastConnect) para acesso TCP/5432 à réplica PostgreSQL"
  type        = list(string)

  validation {
    condition = (
      length(var.oci_authorized_cidrs) > 0 &&
      alltrue([for cidr in var.oci_authorized_cidrs : can(cidrnetmask(cidr)) && cidr != "0.0.0.0/0"])
    )
    error_message = "oci_authorized_cidrs deve conter ao menos um CIDR IPv4 válido e nunca pode incluir 0.0.0.0/0."
  }
}

variable "lab_role_arn" {
  description = "ARN da IAM Role pré-existente do AWS Academy Learner Lab (LabRole), sem criação de roles customizadas"
  type        = string

  validation {
    condition     = can(regex("^arn:aws:iam::[0-9]{12}:role/.+$", var.lab_role_arn))
    error_message = "lab_role_arn deve ser um ARN válido de IAM Role AWS (ex: arn:aws:iam::<account-id>:role/LabRole)."
  }
}

variable "lab_instance_profile_name" {
  description = "Nome do Instance Profile pré-existente associado à LabRole no AWS Academy Learner Lab"
  type        = string
  default     = "LabInstanceProfile"

  validation {
    condition     = length(trimspace(var.lab_instance_profile_name)) > 0
    error_message = "lab_instance_profile_name não pode ser vazio."
  }
}

variable "instance_type" {
  description = "Tipo da instância EC2 que hospeda o PostgreSQL 15 de réplica lógica"
  type        = string
  default     = "t3.small"
}

variable "ami_id" {
  description = "AMI opcional (Ubuntu 22.04 LTS x86_64); quando vazia, seleciona automaticamente a imagem oficial mais recente"
  type        = string
  default     = ""
}

variable "associate_public_ip_address" {
  description = "Associa IP público na interface da sub-rede para permitir saída HTTPS/PGDG sem NAT Gateway pago no Learner Lab"
  type        = bool
  default     = true
}

variable "root_volume_size_gb" {
  description = "Tamanho em GB do volume raiz EBS GP3 da instância EC2"
  type        = number
  default     = 20

  validation {
    condition     = var.root_volume_size_gb >= 20 && floor(var.root_volume_size_gb) == var.root_volume_size_gb
    error_message = "root_volume_size_gb deve ser um inteiro maior ou igual a 20."
  }
}

variable "data_volume_size_gb" {
  description = "Tamanho em GB do volume dedicado EBS GP3 montado em /var/lib/postgresql"
  type        = number
  default     = 30

  validation {
    condition     = var.data_volume_size_gb >= 20 && floor(var.data_volume_size_gb) == var.data_volume_size_gb
    error_message = "data_volume_size_gb deve ser um inteiro maior ou igual a 20."
  }
}

variable "data_volume_iops" {
  description = "IOPS provisionados no volume EBS GP3 de dados PostgreSQL"
  type        = number
  default     = 3000

  validation {
    condition     = var.data_volume_iops >= 3000 && var.data_volume_iops <= 16000
    error_message = "data_volume_iops deve estar entre 3000 e 16000 para EBS GP3."
  }
}

variable "data_volume_throughput_mbps" {
  description = "Throughput em MB/s do volume EBS GP3 de dados PostgreSQL"
  type        = number
  default     = 125

  validation {
    condition     = var.data_volume_throughput_mbps >= 125 && var.data_volume_throughput_mbps <= 1000
    error_message = "data_volume_throughput_mbps deve estar entre 125 e 1000 para EBS GP3."
  }
}

variable "oci_primary_pg_host" {
  description = "Endereço IP ou hostname do PostgreSQL primário da OCI usado como origem da subscription lógica"
  type        = string
  default     = ""
}

variable "oci_primary_pg_port" {
  description = "Porta TCP do PostgreSQL primário da OCI"
  type        = number
  default     = 5432

  validation {
    condition     = var.oci_primary_pg_port >= 1 && var.oci_primary_pg_port <= 65535
    error_message = "oci_primary_pg_port deve estar entre 1 e 65535."
  }
}

variable "oci_primary_pg_user" {
  description = "Usuário dedicado de replicação lógica no PostgreSQL primário da OCI"
  type        = string
  default     = "solidaryrepl"

  validation {
    condition     = can(regex("^[A-Za-z0-9_]+$", var.oci_primary_pg_user))
    error_message = "oci_primary_pg_user deve conter apenas letras, números e underscore."
  }
}

variable "oci_primary_pg_sslmode" {
  description = "Modo SSL/TLS obrigatório para conexão de replicação lógica com a OCI"
  type        = string
  default     = "require"

  validation {
    condition     = contains(["require", "verify-ca", "verify-full"], var.oci_primary_pg_sslmode)
    error_message = "oci_primary_pg_sslmode deve ser require, verify-ca ou verify-full."
  }
}

variable "replication_secret_arn" {
  description = "ARN opcional no AWS Secrets Manager contendo a senha do usuário de replicação (nunca armazene senhas em texto claro no user_data)"
  type        = string
  default     = ""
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
