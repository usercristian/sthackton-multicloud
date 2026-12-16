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
  default     = false
}
