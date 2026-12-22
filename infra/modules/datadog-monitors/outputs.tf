output "http_5xx_error_rate_monitor_id" {
  description = "ID do monitor Datadog de taxa de erros HTTP 5xx"
  value       = datadog_monitor.http_5xx_error_rate.id
}

output "http_4xx_error_rate_monitor_id" {
  description = "ID do monitor Datadog de taxa de erros HTTP 4xx"
  value       = datadog_monitor.http_4xx_error_rate.id
}

output "http_latency_p95_monitor_id" {
  description = "ID do monitor Datadog de latência HTTP p95"
  value       = datadog_monitor.http_latency_p95.id
}

output "host_connectivity_monitor_id" {
  description = "ID do monitor Datadog de falha de conectividade / host down"
  value       = datadog_monitor.host_connectivity.id
}

output "self_healing_webhook_name" {
  description = "Nome do webhook Datadog de self-healing (null quando desabilitado)"
  value       = length(datadog_webhook.self_healing) > 0 ? datadog_webhook.self_healing[0].name : null
}

output "synthetics_test_ids" {
  description = "Mapa de IDs dos testes sintéticos HTTP por serviço"
  value       = { for svc, test in datadog_synthetics_test.service_health : svc => test.id }
}

output "monitor_names" {
  description = "Mapa com os nomes dos monitores Datadog versionados"
  value = {
    http_5xx_error_rate = datadog_monitor.http_5xx_error_rate.name
    http_4xx_error_rate = datadog_monitor.http_4xx_error_rate.name
    http_latency_p95    = datadog_monitor.http_latency_p95.name
    host_connectivity   = datadog_monitor.host_connectivity.name
  }
}

output "applied_tags" {
  description = "Lista de tags base aplicadas aos monitores Datadog"
  value       = local.base_datadog_tags
}
