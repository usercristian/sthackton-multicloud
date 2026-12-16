variable "jira_notification_handle" {
  description = "Handle de notificação da integração Datadog -> Jira Service Management acionado em alertas críticos"
  type        = string
  default     = "@jira-solidarytech"

  validation {
    condition     = startswith(trimspace(var.jira_notification_handle), "@")
    error_message = "jira_notification_handle deve iniciar com '@' (ex.: @jira-solidarytech)."
  }
}

variable "monitored_services" {
  description = "Lista de serviços OpenTelemetry monitorados nas queries APM do Datadog"
  type        = list(string)
  default     = ["ngo-service", "donation-service", "volunteer-service"]

  validation {
    condition     = length(var.monitored_services) > 0
    error_message = "monitored_services deve conter pelo menos um serviço."
  }
}

variable "monitored_environments" {
  description = "Lista de ambientes (tag env originada de deployment.environment) cobertos pelos monitores Datadog"
  type        = list(string)
  default     = ["aws-primary", "oci-prod", "production"]

  validation {
    condition     = length(var.monitored_environments) > 0
    error_message = "monitored_environments deve conter pelo menos um ambiente."
  }
}

variable "trace_metric_prefix" {
  description = "Prefixo das métricas de trace APM emitidas pelo datadog/connector no OpenTelemetry Collector"
  type        = string
  default     = "trace.http.request"

  validation {
    condition     = can(regex("^trace\\.[a-z0-9_.]+$", var.trace_metric_prefix))
    error_message = "trace_metric_prefix deve iniciar com 'trace.' e conter apenas letras minúsculas, números, pontos ou underscores."
  }
}

variable "error_rate_warning_threshold" {
  description = "Limiar de alerta (warning) em percentual para taxa de erros HTTP 5xx"
  type        = number
  default     = 2

  validation {
    condition     = var.error_rate_warning_threshold > 0 && var.error_rate_warning_threshold < 100
    error_message = "error_rate_warning_threshold deve estar entre 0 e 100."
  }
}

variable "error_rate_critical_threshold" {
  description = "Limiar crítico (critical) em percentual para taxa de erros HTTP 5xx"
  type        = number
  default     = 5

  validation {
    condition     = var.error_rate_critical_threshold > var.error_rate_warning_threshold && var.error_rate_critical_threshold <= 100
    error_message = "error_rate_critical_threshold deve ser maior que error_rate_warning_threshold e no máximo 100."
  }
}

variable "latency_p95_warning_seconds" {
  description = "Limiar de alerta (warning) em segundos para latência HTTP p95"
  type        = number
  default     = 0.8

  validation {
    condition     = var.latency_p95_warning_seconds > 0
    error_message = "latency_p95_warning_seconds deve ser maior que zero."
  }
}

variable "latency_p95_critical_seconds" {
  description = "Limiar crítico (critical) em segundos para latência HTTP p95"
  type        = number
  default     = 1.5

  validation {
    condition     = var.latency_p95_critical_seconds > var.latency_p95_warning_seconds
    error_message = "latency_p95_critical_seconds deve ser maior que latency_p95_warning_seconds."
  }
}

variable "host_down_notify_no_data" {
  description = "Notificar ausência de dados no monitor de conectividade de host (mantenha false em laboratórios efêmeros FinOps)"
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
