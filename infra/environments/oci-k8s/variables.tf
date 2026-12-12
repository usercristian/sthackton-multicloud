variable "tenancy_ocid" {
  description = "OCID da Tenancy na Oracle Cloud"
  type        = string
}

variable "user_ocid" {
  description = "OCID do usuário IAM"
  type        = string
}

variable "fingerprint" {
  description = "Fingerprint da chave API"
  type        = string
}

variable "private_key_path" {
  description = "Caminho temporário da chave privada API no runner"
  type        = string
}

variable "compartment_ocid" {
  description = "OCID do Compartment da SolidaryTech"
  type        = string
}

variable "region" {
  description = "Região principal da OCI"
  type        = string
  default     = "sa-saopaulo-1"
}

variable "vcn_id" {
  description = "OCID explícito da VCN exportado por infra/environments/oci-data"
  type        = string

  validation {
    condition     = can(regex("^ocid1\\.vcn\\..+$", var.vcn_id))
    error_message = "vcn_id deve ser um OCID válido de VCN OCI (ocid1.vcn...)."
  }
}

variable "lb_subnet_id" {
  description = "OCID explícito da sub-rede pública LB/API exportado por infra/environments/oci-data"
  type        = string

  validation {
    condition     = can(regex("^ocid1\\.subnet\\..+$", var.lb_subnet_id))
    error_message = "lb_subnet_id deve ser um OCID válido de sub-rede OCI (ocid1.subnet...)."
  }
}

variable "oke_subnet_id" {
  description = "OCID explícito da sub-rede privada dos Worker Nodes OKE exportado por infra/environments/oci-data"
  type        = string

  validation {
    condition     = can(regex("^ocid1\\.subnet\\..+$", var.oke_subnet_id))
    error_message = "oke_subnet_id deve ser um OCID válido de sub-rede OCI (ocid1.subnet...)."
  }
}

variable "worker_shape" {
  description = "Shape ativo dos Worker Nodes do OKE (VM.Standard.A1.Flex Always Free sujeito a disponibilidade; A2, E3, E4 e Standard3 sao sob demanda pagos)"
  type        = string
  default     = "VM.Standard.A1.Flex"

  validation {
    condition = contains([
      "VM.Standard.A1.Flex",
      "VM.Standard.A2.Flex",
      "VM.Standard.E3.Flex",
      "VM.Standard.E4.Flex",
      "VM.Standard3.Flex",
    ], var.worker_shape)
    error_message = "worker_shape deve ser VM.Standard.A1.Flex, VM.Standard.A2.Flex, VM.Standard.E3.Flex, VM.Standard.E4.Flex ou VM.Standard3.Flex."
  }
}

variable "enable_x86_fallback" {
  description = "Ativa o Worker Node x86 sob demanda após decisão explícita"
  type        = bool
  default     = false
}

variable "fallback_worker_shape" {
  description = "Shape x86 usado quando enable_x86_fallback=true"
  type        = string
  default     = "VM.Standard.E3.Flex"

  validation {
    condition = contains([
      "VM.Standard.E3.Flex",
      "VM.Standard.E4.Flex",
      "VM.Standard3.Flex",
    ], var.fallback_worker_shape)
    error_message = "fallback_worker_shape deve ser VM.Standard.E3.Flex, VM.Standard.E4.Flex ou VM.Standard3.Flex."
  }
}

variable "fallback_worker_ocpus" {
  description = "OCPUs por Worker Node x86 no modo fallback"
  type        = number
  default     = 2

  validation {
    condition     = var.fallback_worker_ocpus > 0 && floor(var.fallback_worker_ocpus) == var.fallback_worker_ocpus
    error_message = "fallback_worker_ocpus deve ser um inteiro maior que zero."
  }
}

variable "fallback_worker_memory_gb" {
  description = "Memória em GB por Worker Node x86 no modo fallback"
  type        = number
  default     = 12

  validation {
    condition     = var.fallback_worker_memory_gb > 0 && floor(var.fallback_worker_memory_gb) == var.fallback_worker_memory_gb
    error_message = "fallback_worker_memory_gb deve ser um inteiro maior que zero."
  }
}

variable "oke_node_count" {
  description = "Quantidade de Worker Nodes no Node Pool"
  type        = number
  default     = 1
}

variable "worker_ocpus" {
  description = "Quantidade de OCPUs por Worker Node ativo"
  type        = number
  default     = 2

  validation {
    condition     = var.worker_ocpus > 0 && floor(var.worker_ocpus) == var.worker_ocpus
    error_message = "worker_ocpus deve ser um inteiro maior que zero."
  }
}

variable "worker_memory_gb" {
  description = "Memória RAM em GB por Worker Node ativo"
  type        = number
  default     = 12

  validation {
    condition     = var.worker_memory_gb > 0 && floor(var.worker_memory_gb) == var.worker_memory_gb
    error_message = "worker_memory_gb deve ser um inteiro maior que zero."
  }
}

variable "oke_fault_domains" {
  description = "Fault Domains permitidos para alocação dos Worker Nodes"
  type        = list(string)
  default     = ["FAULT-DOMAIN-1"]
}
