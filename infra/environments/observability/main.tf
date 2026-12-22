locals {
  finops_tags = {
    Project     = "SolidaryTech"
    Environment = "Production"
    CostCenter  = "NGO-Core"
    ManagedBy   = "Terraform-Observability"
    Layer       = "observability"
  }
}

module "datadog_monitors" {
  source = "../../modules/datadog-monitors"

  jira_notification_handle         = var.jira_notification_handle
  monitored_services               = var.monitored_services
  monitored_environments           = var.monitored_environments
  trace_metric_prefix              = var.trace_metric_prefix
  error_rate_warning_threshold     = var.error_rate_warning_threshold
  error_rate_critical_threshold    = var.error_rate_critical_threshold
  http_4xx_rate_warning_threshold  = var.http_4xx_rate_warning_threshold
  http_4xx_rate_critical_threshold = var.http_4xx_rate_critical_threshold
  latency_p95_warning_seconds      = var.latency_p95_warning_seconds
  latency_p95_critical_seconds     = var.latency_p95_critical_seconds
  host_down_notify_no_data         = var.host_down_notify_no_data
  github_repository                = var.github_repository
  github_dispatch_ref              = var.github_dispatch_ref
  github_dispatch_token            = var.github_dispatch_token
  default_remediation_deployment   = var.default_remediation_deployment
  synthetics_base_url              = var.synthetics_base_url
  synthetics_locations             = var.synthetics_locations
  tags                             = local.finops_tags
}
