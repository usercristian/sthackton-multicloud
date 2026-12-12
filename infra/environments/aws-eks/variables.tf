variable "aws_region" {
  description = "Região AWS do cluster EKS primário"
  type        = string
  default     = "us-east-1"
}

variable "cluster_name" {
  description = "Nome do cluster EKS primário"
  type        = string
  default     = "solidarytech-eks-primary"
}

variable "kubernetes_version" {
  description = "Versão Kubernetes do cluster EKS (1.31 ou 1.32)"
  type        = string
  default     = "1.32"

  validation {
    condition     = contains(["1.31", "1.32"], var.kubernetes_version)
    error_message = "kubernetes_version deve ser 1.31 ou 1.32."
  }
}

variable "vpc_id" {
  description = "ID explícito da VPC exportado por infra/environments/aws-data"
  type        = string

  validation {
    condition     = can(regex("^vpc-[0-9a-f]+$", var.vpc_id))
    error_message = "vpc_id deve ser um identificador de VPC AWS válido (ex: vpc-0123456789abcdef0)."
  }
}

variable "subnet_ids" {
  description = "Lista explícita de pelo menos 2 IDs de sub-redes em AZs distintas exportados por infra/environments/aws-data"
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
  description = "ARN da IAM Role pré-existente confiável por eks.amazonaws.com para o control plane EKS"
  type        = string

  validation {
    condition     = can(regex("^arn:aws:iam::[0-9]{12}:role/.+$", var.cluster_role_arn))
    error_message = "cluster_role_arn deve ser um ARN válido de IAM Role AWS."
  }
}

variable "node_role_arn" {
  description = "ARN da IAM Role pré-existente confiável por ec2.amazonaws.com para o EKS Node Group (distinta de cluster_role_arn)"
  type        = string

  validation {
    condition     = can(regex("^arn:aws:iam::[0-9]{12}:role/.+$", var.node_role_arn))
    error_message = "node_role_arn deve ser um ARN válido de IAM Role AWS."
  }

  validation {
    condition     = var.node_role_arn != var.cluster_role_arn
    error_message = "node_role_arn deve ser distinto de cluster_role_arn: o control plane EKS exige uma role confiável por eks.amazonaws.com e o Node Group exige uma role distinta confiável por ec2.amazonaws.com."
  }
}

variable "public_access_cidrs" {
  description = "CIDRs permitidos para o endpoint público da API do EKS"
  type        = list(string)
  default     = ["0.0.0.0/0"]
}

variable "node_instance_types" {
  description = "Tipos econômicos de instância EC2 do Node Group (t3.small ou t3.medium)"
  type        = list(string)
  default     = ["t3.medium"]
}

variable "node_desired_size" {
  description = "Quantidade desejada de worker nodes no EKS"
  type        = number
  default     = 2
}

variable "node_min_size" {
  description = "Quantidade mínima de worker nodes no EKS"
  type        = number
  default     = 1
}

variable "node_max_size" {
  description = "Quantidade máxima de worker nodes no EKS"
  type        = number
  default     = 2
}

variable "node_disk_size_gb" {
  description = "Tamanho em GB do volume raiz dos worker nodes EKS"
  type        = number
  default     = 20
}
