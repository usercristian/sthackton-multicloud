# SolidaryTech — Arquitetura e Uso da Observabilidade

## 1. Escopo e estado da validação

Este guia descreve os quatro passos do ACP-002 configurados no repositório: Prometheus, Grafana, Loki, Grafana Alloy e métricas do Traefik (Passo 1); OpenTelemetry Collector e instrumentação OTLP dos três microsserviços (Passo 2, seções 8 e 9); regras SRE, SLOs, Alertmanager e workflow consumidor de self-healing (Passo 3, seção 10); e exportação Datadog, APM/Watchdog e o ciclo ITSM/Jira Service Management + Slack (Passo 4, seção 11 e [runbook](./itsm-aiops-postmortem-runbook.md)). Os manifests e scripts foram validados localmente; nenhuma implantação ou integração externa foi executada/validada no OKE ou nas contas Datadog/Jira/Slack.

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

O Node Pool configurado para `oci-prod` usa `VM.Standard.A1.Flex` (ARM64) como padrão, com 1 nó, 2 OCPUs, 12 GB de memória e boot volume de 50 GB (dentro do perfil Always Free até 2 OCPUs / 12 GB, sujeito à disponibilidade de capacidade na região `sa-saopaulo-1`). Quando `allow_paid_fallback=true`, o ciclo Terraform pode recorrer a shapes x86 sob demanda (`VM.Standard.E4.Flex`, `VM.Standard.E3.Flex` ou `VM.Standard3.Flex`); `VM.Standard.A2.Flex` também é suportado pelo módulo como shape ARM64 sob demanda (pago, fora do Always Free). Na estratégia multicloud e de DR, o cluster OKE atua como ambiente de computação efêmero/Warm Standby, não devendo ser assumido como custo zero sem validação prévia no OCI Cost Analysis (especialmente em relação a fallback sob demanda, PostgreSQL gerenciado, NAT Gateway e Load Balancers). Os componentes da stack com `nodeSelector` nos values restringem apenas `kubernetes.io/os: linux` (suportando nós `arm64` e `amd64`); o comando de instalação do Traefik não define `nodeSelector`.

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
5. Se o GitHub Actions Secret `DD_API_KEY` estiver configurado, o workflow de bootstrap sincroniza-o sem exibi-lo para o Secret Kubernetes `datadog-secret` no namespace `observability`, com as chaves `api-key` e `site`. A variável opcional `DD_SITE` vem de GitHub Actions Variables e usa `datadoghq.com` como padrão. Sem `DD_API_KEY`, o bootstrap avisa e preserva qualquer Secret Datadog já existente. Veja a decisão de provisionamento e o procedimento de rotação no [runbook ITSM/AIOps](./itsm-aiops-postmortem-runbook.md).

Nesta implementação, `DD_API_KEY` é recebido do GitHub Actions Secret conforme solicitado para o Passo 4, em vez de ser lido do OCI Vault como previa o baseline original do ACP-002. Isso coloca a credencial no escopo de confiança do workflow e no Secret Kubernetes resultante; o valor não é versionado nem gravado em logs. A sincronização acontece somente ao executar novamente o bootstrap, sem rotação contínua.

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

O dashboard provisionado como `SolidaryTech - Observability Overview` tem cinco seções:

1. **Saúde e consumo do cluster ARM64:** estado Ready do nó, CPU/memória do nó e uso de CPU/memória dos Pods no namespace `solidarytech`.
2. **Tráfego e erros observados pelo Traefik:** taxa de requests e taxa de respostas HTTP 5xx, agrupadas por entrypoint.
3. **Logs recentes de `solidarytech`:** fluxo de logs do Loki filtrado por `k8s_namespace_name="solidarytech"`, label criado na ingestão OTLP a partir do atributo `k8s.namespace.name` adicionado pelo processor `k8sattributes`.
4. **Métricas RED por microsserviço:** taxa de requests, taxa de 5xx e latência p95 em milissegundos, com séries agregadas por `service_name`.
5. **SRE de `donation-service`:** disponibilidade e latência p95 de 24 horas comparadas aos SLOs, consumo dos error budgets e estado das séries `ALERTS` do namespace `solidarytech`.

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

## 7. Trilha de observabilidade e próximo incremento

Os quatro passos estão implementados no repositório e têm validações locais. Isso não confirma implantação no OKE, ingestão no Datadog ou configuração efetiva das integrações Jira/Slack; essas validações externas permanecem pendentes.

```mermaid
flowchart LR
    BASE["Passo 1: Prometheus, Grafana, Loki e Alloy"]
    OTEL["Passo 2: OTel Collector e instrumentação"]
    ALERT3A["Passo 3A: SLOs, PrometheusRule e Alertmanager"]
    ALERT3B["Passo 3B: workflow GitHub e Self-Healing"]
    DD["Passo 4: Datadog APM/Watchdog, Jira Service Management e Slack"]
    BASE --> OTEL --> ALERT3A --> ALERT3B --> DD
    OTEL -->|métricas| BASE
    OTEL -->|logs| BASE
```

| Passo | Estado e incremento | Integração com a base |
|---|---|---|
| 2 | Implementado: Collector OTLP gRPC `4317` e HTTP `4318`; instrumentação dos serviços Python e Go | Métricas seguem para Prometheus e logs para Loki; melhora a observabilidade por aplicação sem substituir a coleta de infraestrutura. |
| 3A | Implementado: SLOs, regras de alerta e Alertmanager enviando `repository_dispatch` ao GitHub | Usa métricas OTel e de Kubernetes; o token é lido do OCI Vault pelo Secret Kubernetes dedicado. |
| 3B | Implementado: workflow consumidor, `kubectl rollout restart`, validação de saúde e sumário auditável | Libera TCP/6443 temporariamente para o IP `/32` do runner e revoga/verifica a regra em cleanup; a execução live no OKE não foi realizada. |
| 4 | Implementado no repositório: exporter Datadog em traces/métricas, APM/Watchdog e runbook de ITSM | `DD_API_KEY` do GitHub Actions Secret é sincronizado para `datadog-secret`; Prometheus e Loki permanecem ativos. O setup externo e a associação automatizada Jira/self-healing ainda precisam ser aplicados/validados nas respectivas contas. |

## 8. Passo 2, Etapa A: OpenTelemetry Collector

A Etapa A provisiona a infraestrutura do Collector; a instrumentação dos microsserviços está descrita na seção 9. Os manifestos ficam em [`k8s/observability/otel-collector/`](../k8s/observability/otel-collector/) e são aplicados pela mesma Application ArgoCD, via `kustomization.yaml` de `k8s/observability/`.

```mermaid
flowchart LR
    APP["ngo-service, volunteer-service e donation-service"]
    SVC["Service otel-collector<br/>4317 gRPC / 4318 HTTP"]
    COL["OTel Collector<br/>memory_limiter, k8sattributes, batch"]
    DDC["datadog/connector<br/>APM trace metrics"]
    PROM["Prometheus<br/>ServiceMonitor na porta 8889"]
    LOKI["Loki /otlp"]
    DD["Datadog exporter"]
    APP -->|OTLP| SVC --> COL
    COL -->|métricas| PROM
    COL -->|traces| DDC
    DDC -->|traces| DD
    DDC -->|trace metrics| PROM
    DDC -->|trace metrics| DD
    COL -->|métricas OTLP| DD
    COL -->|logs| LOKI
```

| Item | Configuração |
|---|---|
| Imagem | `otel/opentelemetry-collector-contrib:0.114.0`, multi-arch (`linux/amd64` e `linux/arm64`), com `nodeSelector` `kubernetes.io/os: linux` |
| Execução | Deployment com 1 réplica em modo gateway; `k8sattributes` associa telemetria aos Pods pelo IP da conexão ou por `k8s.pod.ip`/`k8s.pod.uid` |
| RBAC | ClusterRole somente leitura (`get`, `list`, `watch`) em `pods`, `namespaces`, `nodes` e `replicasets` |
| Métricas | Exporters `prometheus` em `0.0.0.0:8889` e `datadog` em paralelo; o receiver de métricas também consome `datadog/connector` para enviar métricas APM `trace.*`; Prometheus mantém o prefixo `solidarytech_otel`, atributos de recurso convertidos em labels e raspagem a cada 30s |
| Logs | Exporter `otlphttp/loki` para `http://loki.observability.svc.cluster.local:3100/otlp` |
| Traces | Exporters `debug` (`verbosity: basic`) e `datadog/connector` no pipeline de entrada; o connector calcula trace metrics antes de encaminhar os traces ao pipeline/exporter Datadog e aplica os remapeamentos de nomes HTTP |
| Credenciais Datadog | Variáveis `DD_API_KEY` e `DD_SITE` opcionais obtidas do Secret `datadog-secret`; sem chave válida o exporter não encerra o processo, enquanto Prometheus e Loki continuam configurados |
| Saúde | Extensão `health_check` em `0.0.0.0:13133`, usada pelas probes |

O `datadog/connector` é configurado como exporter do pipeline de traces e receiver do pipeline de métricas. Isso produz as métricas APM agregadas a partir dos spans sem depender do feature gate `exporter.datadogexporter.DisableAPMStats`; um pipeline de traces separado encaminha os spans processados ao exporter Datadog.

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

## 10. Passo 3: SRE, alertas e autorrecuperação

### 10.1 SLIs, SLOs e error budgets do `donation-service`

Os SLOs desta etapa usam uma janela móvel de 24 horas. A retenção atual do Prometheus é de 2 dias; portanto, esta janela cabe na retenção sem ampliar armazenamento efêmero. A disponibilidade considera as requisições HTTP instrumentadas, excluindo `/health`:

| SLI | Definição | SLO | Error budget na janela de 24h |
|---|---|---|---|
| Disponibilidade | `1 - (requests HTTP 5xx / total de requests)` | `>= 99.9%` | Até `0.1%` das requests pode retornar 5xx. O painel mostra a fração desse orçamento já consumida. |
| Latência | Percentil 95 da duração das requests HTTP | `<= 500 ms` | Para expressar o objetivo p95 como orçamento, considera-se que pelo menos `95%` das requests devem terminar em até 500 ms; até `5%` acima do limite compõem o orçamento de latência. |

As métricas HTTP do `donation-service` usam a convenção Go `solidarytech_otel_http_server_request_duration_seconds_*`; a latência é convertida de segundos para milissegundos nos painéis. Um período sem tráfego não é contado como 100% de disponibilidade: as consultas retornam sem amostras e o SLI fica sem valor.

As regras `SolidaryTechDonationSloAvailabilityBurn` e `SolidaryTechDonationSloLatencyBurn` alertam quando o burn rate de uma hora excede `14.4x` o orçamento correspondente por cinco minutos. Para disponibilidade, o orçamento-base é `0.1%`; para latência, é `5%` de requests acima de 500 ms. Esses limiares de burn rápido complementam, mas não substituem, os SLOs de 24 horas.

O dashboard compara disponibilidade e p95 atuais de 24 horas aos alvos de `99.9%` e `500 ms`, respectivamente, e mostra o percentual de consumo de cada orçamento. Um consumo acima de `100%` indica orçamento excedido. O painel de alertas consulta `ALERTS{namespace="solidarytech"}`.

### 10.2 PrometheusRule e Alertmanager

A `PrometheusRule` `solidarytech-sre`, no namespace `observability`, tem o label `release: kube-prometheus-stack`, correspondente ao nome do release Helm que o Prometheus Operator usa no seletor padrão de regras. Ela cria métricas de recording para RED e SLO, além dos alertas:

- `SolidaryTechHighHttp5xxRate`: mais de 5% de respostas 5xx por serviço na janela de 5 minutos, por pelo menos um minuto. A expressão considera tanto a convenção de métricas Python quanto a Go.
- `SolidaryTechDeploymentUnavailable`: zero réplicas disponíveis em um dos três Deployments, por pelo menos um minuto.
- `SolidaryTechDonationSloAvailabilityBurn` e `SolidaryTechDonationSloLatencyBurn`: burn acelerado dos orçamentos do `donation-service`.

Os alertas críticos de 5xx e indisponibilidade têm labels `namespace`, `service`, `deployment` e `self_healing="true"`. O Alertmanager roteia alertas do namespace `solidarytech` com severidade crítica ou `self_healing="true"` ao receiver `github-self-healing`; os demais e o watchdog usam o receiver `null`.

O Alertmanager `v0.35.1` usa o `webhook_configs.payload` para enviar diretamente ao endpoint `repository_dispatch` do repositório. O payload contém `event_type: solidarytech-self-healing` e os campos de `client_payload` `service`, `deployment`, `alert_name`, `severity` e `summary`. A autenticação Bearer lê o PAT do arquivo montado em `/etc/alertmanager/secrets/alertmanager-github-secret/github-token`; os cabeçalhos `Accept` e `X-GitHub-Api-Version` seguem o contrato da API GitHub.

O workflow [.github/workflows/self-healing.yml](../.github/workflows/self-healing.yml) consome o evento e também permite execuções manuais auditáveis. O ciclo Datadog/Jira/Slack está descrito no [runbook ITSM/AIOps](./itsm-aiops-postmortem-runbook.md); essa integração externa não altera o mecanismo de alertas e self-healing do Passo 3.

### 10.3 PAT do GitHub no OCI Vault

Crie manualmente no Vault `solidarytech-vault-prod` um secret chamado `solidarytech-github-self-healing-token`, criptografado com a chave existente `solidarytech-master-key`, e publique o PAT no estágio `CURRENT`. Prefira um fine-grained PAT restrito ao repositório `usercristian/sthackton-multicloud`, com a permissão mínima `Contents: read and write` necessária para `repository_dispatch`. Não registre o valor do token em arquivos, histórico de shell, logs ou sumários.

O preflight não gera nem exige esse secret. O bootstrap lê o token somente quando o secret está ativo e sincroniza o valor para o Secret Kubernetes `alertmanager-github-secret`, chave `github-token`. Se o Vault ainda não tiver o PAT, o bootstrap não falha: cria um Secret placeholder vazio somente se o Secret Kubernetes ainda não existir, ou preserva o Secret existente. Nesse estado, a autenticação dos dispatches não funcionará. Depois de cadastrar ou rotacionar o PAT no Vault, execute o bootstrap GitOps novamente para atualizar o Secret Kubernetes; não há sincronização contínua nesta etapa.

### 10.4 Etapa 3B: workflow de self-healing

O workflow é acionado pelo `repository_dispatch` `solidarytech-self-healing` ou manualmente por `workflow_dispatch`. O payload esperado do Alertmanager usa `service`, `deployment`, `alert_name`, `severity` e `summary`; o workflow também aceita `alertname` como alias, valida o tipo do evento e restringe serviço e Deployment a `ngo-service`, `volunteer-service` ou `donation-service`. O timestamp registrado é o timestamp UTC recebido no payload quando presente; como o payload atual não envia timestamp, o workflow registra o horário UTC de recebimento da execução.

Para obter acesso ao OKE, o workflow usa os secrets OCI já padronizados (`OCI_TENANCY_OCID`, `OCI_USER_OCID`, `OCI_FINGERPRINT`, `OCI_PRIVATE_KEY` e `OCI_COMPARTMENT_OCID`), lê `oke_cluster_id` do Terraform State e descobre o IP público do runner por `checkip.amazonaws.com`, com fallback para `ifconfig.me/ip`. Ele adiciona à Security List `solidarytech-sl-public-lb` apenas a regra TCP/6443 para o endereço do runner em `/32`, identificada por `gh-actions-self-healing-<run_id>-<run_attempt>`. As transformações da lista de regras são isoladas em [oci-self-healing-security-list.py](../infra/scripts/oci-self-healing-security-list.py). As atualizações usam o ETag da leitura e repetem a operação após conflito para preservar regras criadas por execuções concorrentes de serviços distintos. O workflow usa um trap durante a etapa de abertura e uma etapa `if: always()` para remover somente essa regra, consultar novamente a Security List e falhar se a regra ainda estiver presente. A chave OCI e o kubeconfig ficam em arquivos temporários com permissões restritas e são removidos na limpeza; nenhum valor secreto é gravado no sumário.

Após abrir o acesso, o job gera o kubeconfig, registra os Pods e as réplicas desejadas antes da ação, executa `kubectl rollout restart` apenas no Deployment validado e aguarda o rollout por até 180 segundos. A validação final exige pelo menos uma réplica desejada e todas as réplicas desejadas prontas/disponíveis; em seguida, encaminha temporariamente a porta do Service para o runner e consulta `/health`, exigindo `status=ok`. O sumário registra o estado antes/depois, o resultado da saúde e o tempo decorrido da execução como MTTR. Um Deployment já escalado para zero é recusado: `rollout restart` não aumenta sua quantidade desejada de réplicas.

### 10.5 Demonstração controlada de self-healing

O fluxo ponta a ponta é: falha transitória observável -> `PrometheusRule` -> Alertmanager -> GitHub `repository_dispatch` -> regra TCP/6443 limitada ao IP do runner -> validação do payload e `rollout restart` -> verificação de réplicas e `/health` -> revogação/validação da regra -> comparação antes/depois no dashboard Grafana. A lista de execuções e o Job Summary do workflow fornecem a trilha auditável; no Grafana, consulte os painéis RED, SLO/Error Budget e `ALERTS{namespace="solidarytech"}`.

Para uma demonstração controlada, prefira `workflow_dispatch`: selecione um microsserviço e informe um motivo não sensível. Essa execução não depende de provocar erros HTTP, não altera dados ou configuração permanente, mas reinicia o Deployment selecionado; execute-a somente em janela autorizada, pois pode causar indisponibilidade breve.

Para demonstrar também a regra real e o `repository_dispatch`, use exclusivamente um OKE isolado de teste, com os mesmos nomes de namespace/Deployments e configuração de alertas, sem dados ou credenciais de produção. Introduza uma falha transitória e reversível apenas no workload de teste, mantendo `spec.replicas >= 1`, que deixe todas as réplicas indisponíveis por mais de um minuto e que seja corrigida por reiniciar os Pods. A regra atual só observa os três Deployments nomeados no namespace `solidarytech`; um Pod genérico ou em outro namespace não a aciona. Não escale o Deployment para zero: além de deixar a falha persistente, isso não é corrigido por `rollout restart` e o workflow recusa esse estado. Não provoque falhas no PostgreSQL/SQS/DynamoDB, não modifique configuração GitOps de produção e não use dados reais para a demonstração. Se não houver um ambiente isolado, use somente `workflow_dispatch` e valide o caminho de alerta por inspeção do estado no Grafana.

As alterações do Passo 3 estão implementadas e podem ser validadas localmente no repositório; isso não afirma que o workflow tenha sido executado ou que a recuperação tenha sido validada no OKE.

## 11. Passo 4: Datadog APM, Watchdog e ITSM

O exporter Datadog do Collector contrib `0.114.0` recebe traces e métricas em paralelo aos exporters Prometheus e Loki. Como essa versão exige uma chave não vazia durante a validação de configuração mesmo com `api.fail_on_invalid_key: false`, o Collector usa o fallback não secreto `not-configured` quando `DD_API_KEY` não está definida. Assim o Collector não encerra na inicialização; sem uma chave válida, a exportação Datadog não terá sucesso, mas os backends open-source continuam configurados. Os logs continuam sendo enviados somente ao Loki.

O bootstrap usa o GitHub Actions Secret `DD_API_KEY` e a variável opcional `DD_SITE`, sincronizados para `datadog-secret`. Essa opção de provisionamento foi solicitada para este Passo 4 e difere do baseline de segredo no OCI Vault; a análise e os trade-offs estão documentados no [runbook ITSM/AIOps](./itsm-aiops-postmortem-runbook.md).

O mapa e as traces que o APM consegue exibir são limitados à instrumentação existente: há spans HTTP nos três serviços, spans PostgreSQL no `ngo-service` e spans DynamoDB no `volunteer-service`. O `donation-service` não tem instrumentação SQL nem spans do cliente SQS neste repositório; por isso, o mapa não deve ser interpretado como cobertura de dependências completa. Alterar essa instrumentação está fora do escopo atual, que preserva os arquivos em `services/`.

O guia de arquitetura do ciclo Datadog Watchdog/Monitor -> Jira Service Management -> Slack, os requisitos de associação de recuperação ao incidente e o template de post-mortem estão no [runbook ITSM/AIOps](./itsm-aiops-postmortem-runbook.md). As regras e conexões nas contas Datadog, Jira e Slack precisam ser configuradas e verificadas fora deste repositório.
