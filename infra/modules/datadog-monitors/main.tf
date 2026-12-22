locals {
  services_scope     = "service IN (${join(",", var.monitored_services)})"
  environments_scope = "env IN (${join(",", var.monitored_environments)})"
  apm_scope          = "${local.services_scope},${local.environments_scope}"
  host_check_scope   = join(",", [for env_name in var.monitored_environments : "\"env:${env_name}\""])

  trace_analytics_services_scope     = "service:(${join(" OR ", var.monitored_services)})"
  trace_analytics_environments_scope = "env:(${join(" OR ", var.monitored_environments)})"
  trace_analytics_scope              = "${local.trace_analytics_services_scope} ${local.trace_analytics_environments_scope}"
  latency_p95_warning_ns             = floor(var.latency_p95_warning_seconds * 1000000000)
  latency_p95_critical_ns            = floor(var.latency_p95_critical_seconds * 1000000000)

  webhook_enabled = trimspace(var.github_repository) != "" && nonsensitive(trimspace(var.github_dispatch_token) != "")
  self_healing_webhook_names = local.webhook_enabled ? {
    for svc in var.monitored_services : svc => "${var.self_healing_webhook_name}-${svc}"
  } : {}
  self_healing_webhook_handles = {
    for svc, name in local.self_healing_webhook_names : svc => "@webhook-${name}"
  }
  http_5xx_webhook_routes = local.webhook_enabled ? join("\n", [
    for svc in var.monitored_services : "{{#is_match \"service.name\" \"${svc}\"}}@webhook-${var.self_healing_webhook_name}-${svc}{{/is_match}}"
  ]) : ""

  service_health_paths = {
    "ngo-service"       = "/ngos/health"
    "donation-service"  = "/donations/health"
    "volunteer-service" = "/volunteers/health"
  }

  synthetics_targets = trimspace(var.synthetics_base_url) != "" ? {
    for svc in var.monitored_services : svc => "${trimsuffix(trimspace(var.synthetics_base_url), "/")}${lookup(local.service_health_paths, svc, "/health")}"
  } : {}

  base_datadog_tags = sort(distinct(concat(
    [for key, value in var.tags : "${lower(key)}:${lower(value)}"],
    [
      "managed_by:terraform",
      "component:observability",
    ]
  )))
}

resource "datadog_webhook" "self_healing" {
  for_each = local.webhook_enabled ? toset(var.monitored_services) : toset([])

  name      = "${var.self_healing_webhook_name}-${each.key}"
  url       = "https://api.github.com/repos/${var.github_repository}/actions/workflows/sre-self-healing.yml/dispatches"
  encode_as = "json"

  custom_headers = jsonencode({
    Authorization          = "Bearer ${var.github_dispatch_token}"
    Accept                 = "application/vnd.github+json"
    "X-GitHub-Api-Version" = "2022-11-28"
  })

  payload = jsonencode({
    ref = var.github_dispatch_ref
    inputs = {
      target_cluster = "oci-oke"
      namespace      = "solidarytech"
      deployment     = each.key
      reason         = "$EVENT_TITLE"
      source         = "datadog-webhook"
    }
  })
}

resource "datadog_monitor" "http_5xx_error_rate" {
  name = "[SolidaryTech] Taxa de erros HTTP 5xx elevada ({{service.name}} / {{env.name}})"
  type = "query alert"

  query = "sum(last_5m):(default_zero(sum:${var.trace_metric_prefix}.errors{${local.apm_scope},http.status_class:5xx} by {service,env}.as_count()) / sum:${var.trace_metric_prefix}.hits{${local.apm_scope}} by {service,env}.as_count()) * 100 > ${var.error_rate_critical_threshold}"

  message = <<-EOT
    A proporção de respostas HTTP 5xx no serviço {{service.name}} (ambiente {{env.name}}) ultrapassou o limiar configurado nos últimos 5 minutos.

    Impacto: falhas de servidor afetando requisições da plataforma SolidaryTech.
    Ação recomendada: inspecionar logs correlacionados via trace_id, status dos pods no namespace solidarytech e saúde do PostgreSQL/DynamoDB.

    {{#is_warning}}
    Alerta de aviso: taxa de erros HTTP 5xx acima de ${var.error_rate_warning_threshold}% em {{service.name}} ({{env.name}}).
    {{/is_warning}}

    {{#is_alert}}
    Incidente crítico: taxa de erros HTTP 5xx acima de ${var.error_rate_critical_threshold}% em {{service.name}} ({{env.name}}).
    ${var.jira_notification_handle}
    ${local.http_5xx_webhook_routes}
    {{/is_alert}}

    {{#is_recovery}}
    Recuperação: taxa de erros HTTP 5xx normalizada em {{service.name}} ({{env.name}}).
    ${var.jira_notification_handle}
    {{/is_recovery}}
  EOT

  monitor_thresholds {
    warning  = tostring(var.error_rate_warning_threshold)
    critical = tostring(var.error_rate_critical_threshold)
  }

  notify_no_data      = false
  require_full_window = false
  include_tags        = true
  renotify_interval   = 0
  priority            = 1

  tags = concat(local.base_datadog_tags, ["sli:availability", "signal:http_5xx"])

  depends_on = [datadog_webhook.self_healing]
}

resource "datadog_monitor" "http_4xx_error_rate" {
  name = "[SolidaryTech] Erros HTTP 4xx elevados ({{service.name}} / {{env.name}})"
  type = "trace-analytics alert"

  query = "trace-analytics(\"${local.trace_analytics_scope} @http.status_code:[400 TO 499]\").rollup(\"count\").by(\"service,env\").last(\"5m\") > ${var.http_4xx_rate_critical_threshold}"

  message = <<-EOT
    A contagem de spans HTTP 4xx no serviço {{service.name}} (ambiente {{env.name}}) ultrapassou o limiar configurado nos últimos 5 minutos.

    Impacto: aumento anormal de erros de cliente (400/404/422) detectados nos traces APM sem acionamento de self-healing automático.
    Ação recomendada: inspecionar payloads, rotas requisitadas e logs correlacionados via trace_id no namespace solidarytech.

    {{#is_warning}}
    Alerta de aviso: mais de ${var.http_4xx_rate_warning_threshold} spans HTTP 4xx em {{service.name}} ({{env.name}}) nos últimos 5 minutos.
    {{/is_warning}}

    {{#is_alert}}
    Alerta de erro de cliente: mais de ${var.http_4xx_rate_critical_threshold} spans HTTP 4xx em {{service.name}} ({{env.name}}) nos últimos 5 minutos.
    ${var.jira_notification_handle}
    {{/is_alert}}

    {{#is_recovery}}
    Recuperação: volume de erros HTTP 4xx normalizado em {{service.name}} ({{env.name}}).
    ${var.jira_notification_handle}
    {{/is_recovery}}
  EOT

  monitor_thresholds {
    warning  = tostring(var.http_4xx_rate_warning_threshold)
    critical = tostring(var.http_4xx_rate_critical_threshold)
  }

  notify_no_data      = false
  require_full_window = false
  include_tags        = true
  renotify_interval   = 0
  priority            = 3

  tags = concat(local.base_datadog_tags, ["sli:client_errors", "signal:http_4xx"])
}

resource "datadog_monitor" "http_latency_p95" {
  name = "[SolidaryTech] Latência HTTP p95 elevada ({{service.name}} / {{env.name}})"
  type = "trace-analytics alert"

  query = "trace-analytics(\"${local.trace_analytics_scope}\").rollup(\"pc95\", \"@duration\").by(\"service,env\").last(\"5m\") > ${local.latency_p95_critical_ns}"

  message = <<-EOT
    A latência p95 dos spans no serviço {{service.name}} (ambiente {{env.name}}) ultrapassou o limiar configurado nos últimos 5 minutos.

    Impacto: degradação de desempenho percebida pelos usuários da plataforma SolidaryTech.
    Ação recomendada: analisar spans lentos no Datadog APM, saturação de CPU/memória nos pods e tempo de resposta do banco de dados.

    {{#is_warning}}
    Alerta de aviso: latência p95 acima de ${var.latency_p95_warning_seconds}s (${local.latency_p95_warning_ns}ns) em {{service.name}} ({{env.name}}).
    {{/is_warning}}

    {{#is_alert}}
    Incidente crítico: latência p95 acima de ${var.latency_p95_critical_seconds}s (${local.latency_p95_critical_ns}ns) em {{service.name}} ({{env.name}}).
    ${var.jira_notification_handle}
    {{/is_alert}}

    {{#is_recovery}}
    Recuperação: latência p95 normalizada em {{service.name}} ({{env.name}}).
    ${var.jira_notification_handle}
    {{/is_recovery}}
  EOT

  monitor_thresholds {
    warning  = tostring(local.latency_p95_warning_ns)
    critical = tostring(local.latency_p95_critical_ns)
  }

  notify_no_data      = false
  require_full_window = false
  include_tags        = true
  renotify_interval   = 0
  priority            = 2

  tags = concat(local.base_datadog_tags, ["sli:latency", "signal:p95_duration"])
}

resource "datadog_monitor" "host_connectivity" {
  name = "[SolidaryTech] Falha de conectividade ou host indisponível ({{host.name}})"
  type = "service check"

  query = "\"datadog.agent.up\".over(${local.host_check_scope}).by(\"host\").last(2).count_by_status()"

  message = <<-EOT
    Detectada perda de conectividade do agente/collector ou queda de nó Kubernetes no host {{host.name}}.

    Impacto: possível indisponibilidade de worker node ou interrupção na coleta de telemetria do cluster ativo.
    Ação recomendada: verificar estado dos nós Kubernetes (`kubectl get nodes`), instâncias EC2/OKE e pods do OpenTelemetry Collector.

    {{#is_alert}}
    Incidente crítico: host ou agente indisponível em {{host.name}}.
    ${var.jira_notification_handle}
    {{/is_alert}}

    {{#is_no_data}}
    Sem dados: nenhum sinal recebido do agente/collector em {{host.name}} dentro da janela configurada.
    ${var.jira_notification_handle}
    {{/is_no_data}}

    {{#is_recovery}}
    Recuperação: conectividade restabelecida em {{host.name}}.
    ${var.jira_notification_handle}
    {{/is_recovery}}
  EOT

  monitor_thresholds {
    ok       = "1"
    warning  = "1"
    critical = "1"
  }

  notify_no_data    = var.host_down_notify_no_data
  no_data_timeframe = 10
  include_tags      = true
  renotify_interval = 0
  priority          = 1

  tags = concat(local.base_datadog_tags, ["sli:infrastructure", "signal:host_up"])
}

resource "datadog_synthetics_test" "service_health" {
  for_each = local.synthetics_targets

  name      = "[SolidaryTech] Disponibilidade HTTP ${each.key}"
  type      = "api"
  subtype   = "http"
  status    = "live"
  locations = var.synthetics_locations

  request_definition {
    method = "GET"
    url    = each.value
  }

  assertion {
    type     = "statusCode"
    operator = "is"
    target   = "200"
  }

  options_list {
    tick_every           = 60
    min_failure_duration = 0
    min_location_failed  = 1

    retry {
      count    = 1
      interval = 30000
    }
  }

  message = <<-EOT
    O teste sintético HTTP do serviço ${each.key} (${each.value}) falhou mesmo sem depender de tráfego de usuários.

    {{#is_alert}}
    Incidente crítico: serviço ${each.key} indisponível (service is down).
    ${var.jira_notification_handle}
    ${lookup(local.self_healing_webhook_handles, each.key, "")}
    {{/is_alert}}

    {{#is_recovery}}
    Recuperação: serviço ${each.key} voltou a responder HTTP 200.
    ${var.jira_notification_handle}
    {{/is_recovery}}
  EOT

  tags = concat(local.base_datadog_tags, ["sli:availability", "signal:synthetic_health", "service:${each.key}"])

  depends_on = [datadog_webhook.self_healing]
}
