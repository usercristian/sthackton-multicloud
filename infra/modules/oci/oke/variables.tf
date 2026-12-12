variable "compartment_ocid" {
  description = "OCID do Compartment onde o OKE e o OCIR serão criados"
  type        = string
}

variable "vcn_id" {
  description = "OCID da VCN criada pelo módulo network"
  type        = string
}

variable "public_lb_subnet_id" {
  description = "OCID da sub-rede pública (API Endpoint e Load Balancers)"
  type        = string
}

variable "private_oke_subnet_id" {
  description = "OCID da sub-rede privada dos Worker Nodes"
  type        = string
}

variable "kubernetes_version" {
  description = "Versão do Kubernetes suportada pelo OKE na região"
  type        = string
  default     = "v1.36.4"
}

variable "worker_shape" {
  description = "Shape ativo dos Worker Nodes (VM.Standard.A1.Flex Always Free sujeito a disponibilidade; A2, E3, E4 e Standard3 sao sob demanda pagos)"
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
  description = "Ativa o uso do shape x86 configurado para fallback"
  type        = bool
  default     = false
}

variable "fallback_worker_shape" {
  description = "Shape x86 sob demanda usado quando enable_x86_fallback=true"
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

variable "fault_domains" {
  description = "Lista opcional de Fault Domains para restringir o posicionamento dos nós (vazio usa todos os FDs)"
  type        = list(string)
  default     = []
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

variable "node_count" {
  description = "Quantidade de Worker Nodes no pool"
  type        = number
  default     = 2
}

variable "tags" {
  description = "Mapa de tags FinOps obrigatórias"
  type        = map(string)
}