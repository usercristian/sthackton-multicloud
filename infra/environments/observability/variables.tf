variable "datadog_api_url" {
  description = "URL base da API do Datadog correspondente ao DD_SITE do projeto"
  type        = string
  default     = "https://api.datadoghq.com/"

  validation {
    condition     = startswith(var.datadog_api_url, "https://")
    error_message = "datadog_api_url deve iniciar com https://."
  }
}

variable "jira_notification_handle" {
  description = "Handle de notificação do Jira Service Management no Datadog"
  type        = string
  default     = "@jira-solidarytech"
}

variable "monitored_services" {
  description = "Serviços OpenTelemetry monitorados no Datadog APM"
  type        = list(string)
  default     = ["ngo-service", "donation-service", "volunteer-service"]
}

variable "monitored_environments" {
  description = "Ambientes (tag env) incluídos nas queries dos monitores Datadog"
  type        = list(string)
  default     = ["aws-primary", "oci-prod", "production"]
}

variable "trace_metric_prefix" {
  description = "Prefixo das métricas de trace emitidas pelo datadog/connector"
  type        = string
  default     = "trace.http.request"
}

variable "error_rate_warning_threshold" {
  description = "Limiar warning (%) para taxa de erros HTTP 5xx"
  type        = number
  default     = 2
}

variable "error_rate_critical_threshold" {
  description = "Limiar critical (%) para taxa de erros HTTP 5xx"
  type        = number
  default     = 5
}

variable "http_4xx_rate_warning_threshold" {
  description = "Limiar warning (contagem de spans em 5m) para erros HTTP 4xx"
  type        = number
  default     = 10
}

variable "http_4xx_rate_critical_threshold" {
  description = "Limiar critical (contagem de spans em 5m) para erros HTTP 4xx"
  type        = number
  default     = 20
}

variable "latency_p95_warning_seconds" {
  description = "Limiar warning (s) para latência HTTP p95"
  type        = number
  default     = 0.8
}

variable "latency_p95_critical_seconds" {
  description = "Limiar critical (s) para latência HTTP p95"
  type        = number
  default     = 1.5
}

variable "host_down_notify_no_data" {
  description = "Habilita alerta de no-data no monitor de conectividade de host (false por padrão para FinOps efêmero)"
  type        = bool
  default     = true
}

variable "github_repository" {
  description = "Repositório GitHub (owner/repo) para disparo do workflow sre-self-healing.yml via webhook"
  type        = string
  default     = ""
}

variable "github_dispatch_ref" {
  description = "Branch ou tag alvo no workflow_dispatch de sre-self-healing.yml"
  type        = string
  default     = "master"
}

variable "github_dispatch_token" {
  description = "Fine-grained PAT (Actions: Read and write) salvo em secrets.SRE_DISPATCH_TOKEN"
  type        = string
  default     = ""
  sensitive   = true
}

variable "default_remediation_deployment" {
  description = "Deployment padrão enviado no payload JSON do webhook de self-healing"
  type        = string
  default     = "donation-service"
}

variable "synthetics_base_url" {
  description = "URL base HTTP pública do Ingress Traefik para testes sintéticos Datadog (opcional)"
  type        = string
  default     = ""
}

variable "synthetics_locations" {
  description = "Localidades Datadog usadas nos testes sintéticos HTTP"
  type        = list(string)
  default     = ["aws:us-east-1"]
}
