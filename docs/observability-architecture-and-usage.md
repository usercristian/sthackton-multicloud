# SolidaryTech — Arquitetura e Uso da Observabilidade

## 1. Escopo e estado da validação

Este guia descreve a configuração dos Passos 1 e 2 do ACP-002 presente no repositório: Prometheus, Grafana, Loki, Grafana Alloy e métricas do Traefik no namespace `observability` (Passo 1), e o OpenTelemetry Collector com a instrumentação OTLP dos três microsserviços (Passo 2, seções 8 e 9).

Os manifests e charts foram renderizados localmente. A implantação, os pods, os targets e a saúde dos recursos no OKE não foram verificados nesta atualização; não se deve interpretar a configuração versionada como confirmação de que o cluster está operacional.

| Chart ou release | Versão fixada |
|---|---:|
| kube-prometheus-stack | 93.11.0 |
| prometheus-operator-crds | 33.0.2 (`appVersion v0.95.2`) |
| Loki | 7.7.0 |
| Grafana Alloy | 1.16.0 |
| Traefik | 43.0.0 |

As fontes principais são a [Application ArgoCD](../k8s/argocd/solidarytech-observability-oci.yaml), os [values do kube-prometheus-stack](../k8s/observability/kube-prometheus-stack-values.yaml), os [values do Loki](../k8s/observability/loki-values.yaml), os [values do Alloy](../k8s/observability/alloy-values.yaml), o [ServiceMonitor do Traefik](../k8s/observability/traefik-servicemonitor.yaml), o [dashboard provisionado](../k8s/observability/dashboard-solidarytech-overview.yaml) e os scripts de [bootstrap GitOps](../infra/scripts/oci-oke-gitops-bootstrap.sh) e [preflight do OCI Vault](../infra/scripts/oci-secrets-preflight.sh).

## 2. Visão geral e arquitetura implementada

O Node Pool configurado para `oci-prod` usa `VM.Standard.A2.Flex`, arquitetura ARM64, um nó, 2 OCPUs, 12 GB de memória e boot volume de 50 GB. Os componentes da stack com `nodeSelector` nos values estão fixados a Linux ARM64; o comando de instalação do Traefik não define `nodeSelector`.

```mermaid
flowchart LR
    subgraph OKE["OKE - nó ARM64"]
        subgraph OBS["Namespace observability"]
            PROM["Prometheus"]
            GRAF["Grafana"]
            KSM["kube-state-metrics"]
            LOKI["Loki SingleBinary"]
            ALLOY["Grafana Alloy DaemonSet"]
            SM["ServiceMonitor Traefik"]
        end
        NODE["node-exporter"]
        KUBELET["kubelet / cAdvisor"]
        TRAEFIK["Traefik no namespace traefik"]
        APPS["Pods solidarytech"]
        PODLOGS["/var/log/pods"]
    end
    PROM -->|scrape| KSM
    PROM -->|scrape| NODE
    PROM -->|scrape| KUBELET
    KUBELET -->|métricas dos containers| PROM
    PROM -->|scrape via ServiceMonitor| TRAEFIK
    SM -->|seleciona métricas na porta 9100| TRAEFIK
    ALLOY -->|lê logs dos namespaces traefik e argocd| PODLOGS
    PODLOGS --> ALLOY
    ALLOY -->|envia logs| LOKI
    PROM --> GRAF
    LOKI --> GRAF
    TRAEFIK --> APPS
```

| Componente | Responsabilidade e configuração |
|---|---|
| Prometheus | Coleta métricas do cluster, do nó, dos Pods e de `ServiceMonitor`; retenção de 2 dias. |
| Grafana | Interface em `/grafana`, datasource Prometheus e datasource Loki; usa Secret existente para as credenciais administrativas. |
| kube-state-metrics | Expõe métricas sobre o estado de objetos Kubernetes, como nós, Pods e workloads. |
| prometheus-node-exporter | Expõe métricas do sistema operacional do nó ARM64. |
| Loki | Instância `SingleBinary`, uma réplica, armazenamento local efêmero e retenção configurada de 48 horas. |
| Grafana Alloy | DaemonSet que lê logs de `/var/log/pods` nos namespaces `traefik` e `argocd` (o bloco `file_match { enabled = true }` em `loki.source.file` expande os globs de `__path__`), adiciona labels `namespace`, `pod` e `container`, e os envia ao Loki. Os logs de aplicação de `solidarytech` chegam ao Loki via OTLP (seção 9). |
| ServiceMonitor `traefik` | Seleciona o Service Traefik no namespace `traefik` e coleta `/metrics` pela porta nomeada `metrics`, configurada para a porta 9100. |

O Traefik habilita labels de entrypoint. A configuração versionada não habilita explicitamente labels de serviço; portanto, métricas de tráfego por entrypoint são a referência garantida pelo dashboard. Métricas HTTP individuais por microsserviço vêm da instrumentação OpenTelemetry descrita na seção 9.

## 3. Orçamento FinOps e armazenamento efêmero

Os valores abaixo representam requests e limits explicitamente configurados nos values ou no comando Helm do Traefik. Requests são alocações para scheduling; limits são tetos, não consumo garantido.

| Componente | Requests CPU / memória | Limits CPU / memória | Retenção | `emptyDir` |
|---|---|---|---|---:|
| Prometheus Operator | 50m / 128Mi | 200m / 256Mi | — | — |
| Prometheus | 200m / 512Mi | 500m / 1Gi | 2 dias | 4Gi |
| kube-state-metrics | 25m / 64Mi | 100m / 128Mi | — | — |
| node-exporter | 25m / 64Mi | 100m / 128Mi | — | — |
| Grafana | 100m / 256Mi | 250m / 512Mi | — | 1Gi |
| Loki SingleBinary | 100m / 256Mi | 300m / 512Mi | 48 horas | 4Gi |
| Grafana Alloy | 50m / 128Mi | 200m / 256Mi | — | 512Mi |
| Traefik | 100m / 128Mi | Não definido explicitamente pelo bootstrap | — | — |
| **Total explícito** | **650m / 1.536Mi** | **1.650m / 2.816Mi, sem Traefik** | | **9,5Gi** |

O total é uma soma dos recursos configurados para os componentes listados, não uma medição de uso do nó. Não inclui ArgoCD, microsserviços, componentes do sistema, recursos reservados pelo Kubernetes nem requests de sidecars que não estejam explicitados nesses values. A capacidade do nó é bruta; a capacidade `allocatable` será menor.

Os limites de `emptyDir` são tetos de armazenamento efêmero, não reservas de disco. A soma de 9,5Gi pode pressionar o espaço efêmero do nó; esses dados podem ser perdidos quando o Pod ou nó é removido. Loki não usa PVC e não oferece persistência após perda do armazenamento efêmero.

## 4. Segredos e ordem de provisionamento

1. `oci-secrets-preflight.sh` procura `solidarytech-grafana-admin-password` no Vault `solidarytech-vault-prod`. Se estiver ausente, gera uma senha alfanumérica de 20 caracteres e a cria como secret `CURRENT`. Se já existir, preserva o valor.
2. O bootstrap valida o cluster, cria o namespace `observability`, lê a senha do Vault e cria/atualiza o Secret Kubernetes `grafana-admin-secret`, com as chaves `admin-user` e `admin-password`, sem imprimir o conteúdo.
3. Antes de aplicar a Application, o bootstrap verifica os dez CRDs. Se um CRD existente declara a versão `0.95.2` e não pertence a outro release Helm ou Application ArgoCD, o script transfere sua propriedade ao release Helm e remove os marcadores de tracking do ArgoCD. Conflitos ou versões diferentes interrompem o bootstrap sem sobrescrever o proprietário. Em seguida, instala ou atualiza `prometheus-community/prometheus-operator-crds` na versão `33.0.2`; essa versão declara `appVersion v0.95.2`, igual à versão do Prometheus Operator usada pelo kube-prometheus-stack `93.11.0`. O Helm espera os CRDs ficarem estabelecidos antes de continuar.
4. O bootstrap aplica a Application `solidarytech-observability-oci`. O kube-prometheus-stack tem `crds.enabled: false`: a Application não tenta gerenciar os mesmos CRDs que o release Helm separado.

O release dos CRDs é parte da infraestrutura necessária ao Operator. Não o desinstale: a documentação do chart alerta que a remoção pode excluir os CRDs e os recursos customizados dependentes.

Em uma migração de cluster existente, suspenda a sincronização automática com prune da Application antes de publicar a alteração de `crds.enabled` e execute o workflow de bootstrap de forma controlada. A Application atual tem prune automático; se o ArgoCD sincronizar primeiro a remoção dos CRDs do chart principal, poderá removê-los antes da transferência. A migração no OKE não foi executada nem validada nesta atualização.

### Recuperar a senha do Grafana

Use um terminal local e privado com OCI CLI autenticada. Substitua `$VAULT_ID` por um valor obtido por procedimento autorizado; não registre nem compartilhe a saída. Não execute com tracing de shell (`set -x`) e não cole o resultado em logs ou tickets.

```bash
set +x
oci --auth api_key --region sa-saopaulo-1 \
  secrets secret-bundle get-secret-bundle-by-name \
  --vault-id "$VAULT_ID" \
  --secret-name solidarytech-grafana-admin-password \
  --stage CURRENT \
  --query 'data."secret-bundle-content".content' \
  --raw-output | base64 --decode
```

Quando o Load Balancer estiver disponível, acesse `http://<IP_TRAEFIK>/grafana` e use o usuário `admin`. O IP deve ser obtido do sumário do workflow; este guia não contém OCIDs nem valores de credenciais.

## 5. Dashboard e consultas

O dashboard provisionado como `SolidaryTech - Observability Overview` tem três seções:

1. **Saúde e consumo do cluster ARM64:** estado Ready do nó, CPU/memória do nó e uso de CPU/memória dos Pods no namespace `solidarytech`.
2. **Tráfego e erros observados pelo Traefik:** taxa de requests e taxa de respostas HTTP 5xx, agrupadas por entrypoint.
3. **Logs recentes de `solidarytech`:** fluxo de logs do Loki filtrado por `k8s_namespace_name="solidarytech"`, label criado na ingestão OTLP a partir do atributo `k8s.namespace.name` adicionado pelo processor `k8sattributes`.

No Grafana, abra **Explore**, selecione Prometheus ou Loki e execute as consultas abaixo. As métricas só retornarão séries quando os respectivos targets estiverem ativos.

### PromQL

Nó Ready:

```promql
sum(kube_node_status_condition{condition="Ready",status="true"})
```

CPU percentual do nó ARM64:

```promql
100 * (1 - avg by (instance) (rate(node_cpu_seconds_total{mode="idle"}[5m])))
and on (instance) node_uname_info{machine=~"aarch64|arm64"}
```

Memória utilizada percentual do nó ARM64:

```promql
100 * (1 - node_memory_MemAvailable_bytes / node_memory_MemTotal_bytes)
and on (instance) node_uname_info{machine=~"aarch64|arm64"}
```

CPU por Pod dos três microsserviços:

```promql
sum by (pod) (
  rate(container_cpu_usage_seconds_total{
    namespace="solidarytech",
    container!=""
  }[5m])
)
```

Memória por Pod dos três microsserviços:

```promql
sum by (pod) (
  container_memory_working_set_bytes{
    namespace="solidarytech",
    container!=""
  }
)
```

Taxa de requests HTTP observada por entrypoint do Traefik:

```promql
sum by (entrypoint) (rate(traefik_entrypoint_requests_total[5m]))
```

Taxa de respostas HTTP 5xx observada por entrypoint:

```promql
sum by (entrypoint) (
  rate(traefik_entrypoint_requests_total{code=~"5.."}[5m])
)
```

Consulta por serviço Traefik, caso a série e o label `service` estejam disponíveis:

```promql
sum by (service) (
  rate(traefik_service_requests_total{
    service=~".*(ngo-service|donation-service|volunteer-service).*"
  }[5m])
)
```

A consulta por serviço pode não retornar dados com a configuração atual, que habilita explicitamente labels de entrypoint, não de serviço. Métricas HTTP geradas dentro da aplicação são expostas pelo Collector com o prefixo `solidarytech_otel_http_server_` e o label `service_name`. Os nomes diferem entre linguagens: a instrumentação Flask `0.50b0` usa as convenções HTTP anteriores (`http.server.duration`, em milissegundos), e o `otelhttp` Go usa as atuais (`http.server.request.duration`, em segundos). Confirme os nomes exatos em `/graph` do Prometheus antes de criar painéis.

### LogQL

Todos os logs de aplicação de `solidarytech` (recebidos via OTLP):

```logql
{k8s_namespace_name="solidarytech"}
```

Logs de um serviço específico:

```logql
{service_name="ngo-service"}
```

Registros com severidade de erro:

```logql
{k8s_namespace_name="solidarytech"} | severity_text="ERROR"
```

Logs de um trace específico (o `trace_id` também aparece nos logs JSON do stdout):

```logql
{k8s_namespace_name="solidarytech"} | trace_id="<trace_id>"
```

Logs de `traefik` e `argocd` continuam coletados pelo Alloy, com o label `namespace` (por exemplo, `{namespace="traefik"}`).

## 6. Checklist de diagnóstico

As consultas a seguir são exemplos de operação para um ambiente autorizado; não foram executadas nesta atualização.

1. No ArgoCD, confirme que `solidarytech-observability-oci` está sincronizada e saudável.
2. Confirme que o release Helm `prometheus-operator-crds` foi concluído e que os CRDs estão `Established`:

   ```bash
   kubectl get crd prometheuses.monitoring.coreos.com servicemonitors.monitoring.coreos.com
   ```

3. Verifique o Operator, o CR Prometheus e o StatefulSet que ele deve reconciliar:

   ```bash
   kubectl -n observability get deployment/kube-prometheus-stack-operator
   kubectl -n observability get prometheus/kube-prometheus-stack-prometheus
   kubectl -n observability get statefulset
   ```

4. Se o StatefulSet não aparecer, examine as conditions do CR, events do namespace e logs do Deployment do Operator. Redija qualquer informação sensível antes de compartilhar logs.
5. No Grafana Explore, execute a consulta do nó Ready e as consultas PromQL acima. Para verificar os targets por uma conexão local autorizada, use:

   ```bash
   kubectl -n observability port-forward svc/kube-prometheus-stack-prometheus-operated 9090:9090
   ```

   Abra `http://localhost:9090/targets`; não exponha o serviço Prometheus publicamente.
6. Confirme que o DaemonSet Alloy tem um Pod Ready por nó, que o Pod Loki está Ready, que `{namespace="traefik"}` retorna logs recentes coletados pelo Alloy e que `{k8s_namespace_name="solidarytech"}` retorna logs recentes recebidos via OTLP.

## 7. Evolução planejada

```mermaid
flowchart LR
    BASE["Passo 1: Prometheus, Grafana, Loki e Alloy"]
    OTEL["Passo 2: OTel Collector e instrumentação"]
    ALERT["Passo 3: Alertas, Slack e Self-Healing"]
    DD["Passo 4: Datadog APM e Jira Service Management"]
    BASE --> OTEL --> ALERT --> DD
    OTEL -->|métricas| BASE
    OTEL -->|logs| BASE
```

| Passo | Incremento planejado | Integração com a base |
|---|---|---|
| 2 | OTel Collector recebe OTLP gRPC `4317` e HTTP `4318`; instrumentação dos serviços Python e Go | Métricas seguem para Prometheus e logs para Loki; melhora a observabilidade por aplicação sem substituir a coleta de infraestrutura. |
| 3 | Alertas para HTTP 5xx, notificações Slack e Self-Healing por GitHub Actions | Regras customizadas consomem métricas da base; ações no cluster devem usar autorização temporária e revogável para TCP/6443. |
| 4 | Datadog APM/Distributed Tracing e Jira Service Management | Exporter Datadog só será ativado nesta etapa; `DD_API_KEY` e outros tokens devem permanecer no OCI Vault. |

## 8. Passo 2, Etapa A: OpenTelemetry Collector

A Etapa A provisiona a infraestrutura do Collector; a instrumentação dos microsserviços está descrita na seção 9. Os manifestos ficam em [`k8s/observability/otel-collector/`](../k8s/observability/otel-collector/) e são aplicados pela mesma Application ArgoCD, via `kustomization.yaml` de `k8s/observability/`.

```mermaid
flowchart LR
    APP["ngo-service, volunteer-service e donation-service"]
    SVC["Service otel-collector<br/>4317 gRPC / 4318 HTTP"]
    COL["OTel Collector<br/>memory_limiter, k8sattributes, batch"]
    PROM["Prometheus<br/>ServiceMonitor na porta 8889"]
    LOKI["Loki /otlp"]
    DBG["Exporter debug<br/>saída do próprio Pod"]
    APP -->|OTLP| SVC --> COL
    COL -->|métricas| PROM
    COL -->|logs| LOKI
    COL -->|traces| DBG
```

| Item | Configuração |
|---|---|
| Imagem | `otel/opentelemetry-collector-contrib:0.114.0`, multi-arch, com `nodeSelector` ARM64 |
| Execução | Deployment com 1 réplica em modo gateway; `k8sattributes` associa telemetria aos Pods pelo IP da conexão ou por `k8s.pod.ip`/`k8s.pod.uid` |
| RBAC | ClusterRole somente leitura (`get`, `list`, `watch`) em `pods`, `namespaces`, `nodes` e `replicasets` |
| Métricas | Exporter `prometheus` em `0.0.0.0:8889`, prefixo `solidarytech_otel`, atributos de recurso convertidos em labels; raspado a cada 30s |
| Logs | Exporter `otlphttp/loki` para `http://loki.observability.svc.cluster.local:3100/otlp` |
| Traces | Exporter `debug` (`verbosity: basic`), sem backend de armazenamento até o Passo 4 |
| Saúde | Extensão `health_check` em `0.0.0.0:13133`, usada pelas probes |

Limites de memória em três camadas: o container tem limite de 256Mi; `GOMEMLIMIT=190MiB` faz o runtime Go intensificar a coleta de lixo antes desse teto; e `memory_limiter` (primeiro processor de todos os pipelines, `limit_mib: 160`, `spike_limit_mib: 35`) passa a recusar dados acima de 125MiB e força GC ao atingir 160MiB, devolvendo erro aos clientes em vez de o Pod ser encerrado por OOM.

Prevenção de duplicidade de logs: `solidarytech` foi removido da descoberta e do relabel do Alloy. Os logs de aplicação têm uma única origem (OTLP, labels como `k8s_namespace_name` e `service_name`), enquanto `traefik` e `argocd` continuam com a coleta por arquivo do Alloy (label `namespace`).

Observação operacional: o ConfigMap não possui sufixo de hash; após alterar a configuração do Collector, é necessário reiniciar o Deployment para que ela seja recarregada.

## 9. Passo 2, Etapa B: instrumentação OTLP dos microsserviços

Os três microsserviços exportam traces, métricas e logs ao Collector por OTLP HTTP/Protobuf (`otel-collector.observability.svc.cluster.local:4318`, caminhos `/v1/traces`, `/v1/metrics` e `/v1/logs`). O `ngo-service` foi o piloto; `volunteer-service` e `donation-service` seguem o mesmo contrato. Em cada serviço, a integração com o SDK fica isolada em um módulo `telemetry`, e o restante da aplicação apenas inicializa e encerra a telemetria.

### 9.1 Contrato comum

| Aspecto | Comportamento em todos os serviços |
|---|---|
| Ativação | Somente quando `OTEL_EXPORTER_OTLP_ENDPOINT` está definido; sem ele (execução local), o serviço registra logs JSON no stdout e não cria exporters (modo no-op) |
| Protocolo | Sempre HTTP/Protobuf; outro valor em `OTEL_EXPORTER_OTLP_PROTOCOL` gera aviso e é ignorado |
| Recurso | `service.name` (`OTEL_SERVICE_NAME`), atributos de `OTEL_RESOURCE_ATTRIBUTES` (`deployment.environment=oci-prod`) lidos explicitamente, `k8s.pod.ip` (`POD_IP`) e `service.instance.id` (`<hostname>-<pid>`) |
| HTTP | Spans e métricas para todas as rotas, exceto `/health`, para que as probes não gerem telemetria |
| Logs | JSON no stdout com `timestamp`, `level`, `logger`, `message` e, durante um span ativo, `trace_id` e `span_id`; os mesmos registros são exportados via OTLP |
| Encerramento | `force_flush`/`ForceFlush` e `shutdown`/`Shutdown` de cada provider em chamadas independentes; repetir o encerramento não tem efeito |
| Credenciais | A telemetria não usa credenciais; `DATABASE_URL` e chaves AWS não são registradas em logs nem em atributos |

Configuração Kubernetes: cada Deployment base define `OTEL_SERVICE_NAME` e `POD_IP` (downward API) e referencia `OTEL_EXPORTER_OTLP_ENDPOINT`, `OTEL_EXPORTER_OTLP_PROTOCOL` e `OTEL_RESOURCE_ATTRIBUTES` do ConfigMap `solidarytech-config` com `optional: true`. Os valores ficam no overlay `oci-prod`; um ambiente sem essas chaves executa os serviços em modo no-op.

### 9.2 Serviços Python (`ngo-service` e `volunteer-service`)

| Aspecto | Implementação |
|---|---|
| Dependências | `opentelemetry-api`, `opentelemetry-sdk` e `opentelemetry-exporter-otlp-proto-http` `1.29.0`; `opentelemetry-instrumentation-flask` `0.50b0`; `opentelemetry-instrumentation-psycopg2` `0.50b0` (`ngo-service`) ou `opentelemetry-instrumentation-botocore` `0.50b0` (`volunteer-service`) |
| Inicialização | `telemetry.init(app)` logo após criar a aplicação Flask e antes de criar o pool PostgreSQL ou o recurso DynamoDB, pois as instrumentações precisam envolver essas bibliotecas antes do primeiro uso |
| HTTP | `FlaskInstrumentor` com `excluded_urls=r"^.*/health$"` |
| PostgreSQL (`ngo-service`) | `Psycopg2Instrumentor` com `enable_commenter=False`; os spans contêm o SQL com placeholders, sem valores dos parâmetros |
| DynamoDB (`volunteer-service`) | `BotocoreInstrumentor`; os spans contêm a operação e a tabela, sem o conteúdo dos itens |

Prevenção de recursão de logs: o envio OTLP usa `requests`/`urllib3`, o AWS SDK usa `botocore`/`urllib3`, e o próprio SDK registra falhas de exportação. Esses loggers (`urllib3`, `requests`, `botocore` no `volunteer-service` e `opentelemetry`) são elevados para `WARNING`, e um filtro impede que seus registros cheguem ao `LoggingHandler` OTLP; eles continuam visíveis no stdout. Assim, uma falha de exportação não gera novos logs para exportar.

Isolamento pós-fork no Gunicorn: `gunicorn.conf.py` fixa `preload_app = False`. Cada worker importa `app.py` depois do `fork()`, criando suas próprias conexões e threads de exportação, que não sobreviveriam a um fork. O hook `worker_exit` chama `telemetry.shutdown()`.

### 9.3 Serviço Go (`donation-service`)

| Aspecto | Implementação |
|---|---|
| Dependências | `go.opentelemetry.io/otel`, `otel/trace`, `otel/sdk`, `otel/sdk/metric`, `otlptracehttp` e `otlpmetrichttp` `v1.46.0`; `otel/sdk/log` e `otlploghttp` `v0.22.0`; `contrib/instrumentation/net/http/otelhttp` `v0.71.0`; `contrib/bridges/otelslog` `v0.20.1`. São as versões mais recentes que declaram `go 1.25`, compatíveis com a imagem `golang:1.25.7` do Dockerfile |
| Pacote | `telemetry.Init(ctx)` retorna uma função de encerramento idempotente; providers com `sdktrace.WithBatcher`, `sdkmetric.NewPeriodicReader` e `sdklog.NewBatchProcessor`; propagadores W3C `TraceContext` e `Baggage` |
| HTTP | `otelhttp.NewHandler` envolve o `ServeMux`, com filtro que exclui `/health` e spans nomeados `<método> <caminho>` |
| Logs | `log/slog` com handler JSON no stdout e bridge `otelslog` para OTLP; `trace_id` e `span_id` vêm de `trace.SpanContextFromContext`. A publicação SQS, executada em goroutine, mantém apenas o contexto do span para continuar correlacionada ao trace da requisição |
| Encerramento | Em `SIGINT`/`SIGTERM`, o servidor HTTP finaliza as requisições em andamento e, em seguida, os providers são esvaziados e encerrados, cada um com timeout próprio de 5 segundos |

Prevenção de recursão de logs em Go: `slog.SetDefault` também redireciona o pacote `log`. Por isso, o error handler global do OpenTelemetry escreve apenas no handler JSON do stdout e nunca no logger padrão, que encaminharia o erro de exportação ao exporter OTLP.

O sinal de logs do OpenTelemetry Go ainda é pré-1.0 (`sdk/log` e `otlploghttp` `v0.x`); atualizações dessas dependências devem ser revisadas antes de serem aplicadas.

### 9.4 Prometheus e Loki

Cada worker Gunicorn e cada processo Go exporta métricas cumulativas próprias. `service.instance.id` diferencia esses processos e, com `resource_to_telemetry_conversion` habilitado no Collector, vira o label `service_instance_id`, evitando que séries de processos distintos se sobrescrevam. Cada reinício cria novas séries; agregue por `service_name` ou `k8s_pod_name` nas consultas.

Os logs de aplicação de `solidarytech` passaram a ter uma única origem: OTLP -> Collector -> Loki (`/otlp`). O Alloy não coleta mais esse namespace. O painel `Logs em tempo real` consulta `{k8s_namespace_name="solidarytech"}`. Esse label depende de o `k8sattributes` associar a conexão OTLP ao Pod de origem; se ele estiver ausente, os logs continuam consultáveis por `{service_name="<serviço>"}`.

Saídas que não passam pelo logging da aplicação, como o access log do Gunicorn e mensagens de erro emitidas antes da inicialização da telemetria, ficam disponíveis apenas por `kubectl logs`.
