output "http_5xx_error_rate_monitor_id" {
  description = "ID do monitor Datadog de taxa de erros HTTP 5xx"
  value       = module.datadog_monitors.http_5xx_error_rate_monitor_id
}

output "http_latency_p95_monitor_id" {
  description = "ID do monitor Datadog de latência HTTP p95"
  value       = module.datadog_monitors.http_latency_p95_monitor_id
}

output "host_connectivity_monitor_id" {
  description = "ID do monitor Datadog de falha de conectividade / host down"
  value       = module.datadog_monitors.host_connectivity_monitor_id
}

output "monitor_names" {
  description = "Mapa de nomes dos monitores Datadog provisionados"
  value       = module.datadog_monitors.monitor_names
}

output "applied_tags" {
  description = "Tags base aplicadas aos monitores Datadog"
  value       = module.datadog_monitors.applied_tags
}
