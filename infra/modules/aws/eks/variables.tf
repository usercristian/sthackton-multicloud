variable "cluster_name" {
  description = "Nome do cluster Amazon EKS primário"
  type        = string
  default     = "solidarytech-eks-primary"

  validation {
    condition     = can(regex("^[A-Za-z][A-Za-z0-9-_]{1,99}$", var.cluster_name))
    error_message = "cluster_name deve iniciar com letra e conter apenas letras, números, hífen ou underscore."
  }
}

variable "kubernetes_version" {
  description = "Versão do Kubernetes suportada para o cluster EKS (1.31 ou 1.32)"
  type        = string
  default     = "1.32"

  validation {
    condition     = contains(["1.31", "1.32"], var.kubernetes_version)
    error_message = "kubernetes_version deve ser 1.31 ou 1.32."
  }
}

variable "vpc_id" {
  description = "ID explícito da VPC já provisionada pelo ambiente aws-data (sem criação de segunda VPC)"
  type        = string

  validation {
    condition     = can(regex("^vpc-[0-9a-f]+$", var.vpc_id))
    error_message = "vpc_id deve ser um identificador de VPC AWS válido (ex: vpc-0123456789abcdef0)."
  }
}

variable "subnet_ids" {
  description = "Lista explícita de pelo menos 2 IDs de sub-redes em AZs distintas exportadas por aws-data"
  type        = list(string)

  validation {
    condition = (
      length(var.subnet_ids) >= 2 &&
      alltrue([for id in var.subnet_ids : can(regex("^subnet-[0-9a-f]+$", id))])
    )
    error_message = "subnet_ids deve conter ao menos 2 IDs válidos de sub-rede AWS (subnet-...) em AZs distintas."
  }
}

variable "cluster_role_arn" {
  description = "ARN da IAM Role pré-existente confiável por eks.amazonaws.com para o control plane EKS (não cria roles IAM)"
  type        = string

  validation {
    condition     = can(regex("^arn:aws:iam::[0-9]{12}:role/.+$", var.cluster_role_arn))
    error_message = "cluster_role_arn deve ser um ARN válido de IAM Role AWS confiável por eks.amazonaws.com."
  }
}

variable "node_role_arn" {
  description = "ARN da IAM Role pré-existente confiável por ec2.amazonaws.com para o EKS Managed Node Group (deve ser distinta de cluster_role_arn)"
  type        = string

  validation {
    condition     = can(regex("^arn:aws:iam::[0-9]{12}:role/.+$", var.node_role_arn))
    error_message = "node_role_arn deve ser um ARN válido de IAM Role AWS confiável por ec2.amazonaws.com."
  }

  validation {
    condition     = var.node_role_arn != var.cluster_role_arn
    error_message = "node_role_arn não pode ser igual a cluster_role_arn: o control plane EKS exige uma role confiável por eks.amazonaws.com e o Node Group exige uma role distinta confiável por ec2.amazonaws.com."
  }
}

variable "public_access_cidrs" {
  description = "CIDRs autorizados a acessar o endpoint público da API do EKS"
  type        = list(string)
  default     = ["0.0.0.0/0"]

  validation {
    condition     = length(var.public_access_cidrs) > 0 && alltrue([for c in var.public_access_cidrs : can(cidrnetmask(c))])
    error_message = "public_access_cidrs deve conter ao menos um bloco CIDR IPv4 válido."
  }
}

variable "node_instance_types" {
  description = "Tipos econômicos de instância EC2 para o EKS Managed Node Group (t3.small ou t3.medium)"
  type        = list(string)
  default     = ["t3.medium"]

  validation {
    condition = (
      length(var.node_instance_types) > 0 &&
      alltrue([for t in var.node_instance_types : contains(["t3.small", "t3.medium"], t)])
    )
    error_message = "node_instance_types deve conter apenas t3.small ou t3.medium."
  }
}

variable "node_desired_size" {
  description = "Quantidade desejada de nós no Node Group EKS"
  type        = number
  default     = 2

  validation {
    condition     = var.node_desired_size >= var.node_min_size && var.node_desired_size <= var.node_max_size
    error_message = "node_desired_size deve estar entre node_min_size e node_max_size."
  }
}

variable "node_min_size" {
  description = "Quantidade mínima de nós no Node Group EKS"
  type        = number
  default     = 1

  validation {
    condition     = var.node_min_size >= 1 && floor(var.node_min_size) == var.node_min_size
    error_message = "node_min_size deve ser um inteiro maior ou igual a 1."
  }
}

variable "node_max_size" {
  description = "Quantidade máxima de nós no Node Group EKS"
  type        = number
  default     = 2

  validation {
    condition     = var.node_max_size >= var.node_min_size && floor(var.node_max_size) == var.node_max_size
    error_message = "node_max_size deve ser um inteiro maior ou igual a node_min_size."
  }
}

variable "node_disk_size_gb" {
  description = "Tamanho em GB do volume raiz dos worker nodes EKS"
  type        = number
  default     = 20

  validation {
    condition     = var.node_disk_size_gb >= 20 && floor(var.node_disk_size_gb) == var.node_disk_size_gb
    error_message = "node_disk_size_gb deve ser um inteiro maior ou igual a 20."
  }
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
