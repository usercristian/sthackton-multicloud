# Runbook de ITSM, AIOps e post-mortem

## 1. Objetivo e estado

Este runbook descreve como operar o Passo 4 do ACP-002: exportação OTel para Datadog, validação de APM/Distributed Tracing/Service Map, uso do Watchdog e o ciclo de incidentes com Jira Service Management (JSM) e Slack.

O repositório contém a configuração do Collector e do Secret Kubernetes, mas não confirma que o OKE, Datadog, JSM ou Slack tenham sido configurados ou testados ao vivo. A conexão das contas, a automação Jira/Slack e o fluxo de associação da execução de self-healing ao ticket precisam ser concluídos em ambiente autorizado.

## 2. Credencial e provisionamento

1. Cadastre `DD_API_KEY` como GitHub Actions repository Secret. Se usar um Secret de environment, associe explicitamente o job `bootstrap-gitops` a esse environment antes da execução.
2. Opcionalmente, cadastre `DD_SITE` como GitHub Actions Variable. O padrão é `datadoghq.com`.
3. Execute manualmente `.github/workflows/gitops-oke-bootstrap.yml` em uma janela autorizada. O step de bootstrap recebe os valores do contexto de Actions e, quando a chave não está vazia, cria/atualiza o Secret `datadog-secret` no namespace `observability`, com as chaves `api-key` e `site`.
4. O workflow não imprime o valor da chave. O Deployment referencia ambas as chaves por `secretKeyRef` opcional. Para rotacionar a chave, atualize o GitHub Secret e execute o bootstrap novamente.
5. Se `DD_API_KEY` estiver vazia, o bootstrap emite um aviso e preserva qualquer Secret Datadog que já exista. O Collector usa o fallback não secreto `not-configured` para passar pela validação de configuração do exporter; sem uma chave válida, a entrega Datadog falha, mas os pipelines locais continuam configurados.

Não coloque chaves, URLs privadas de webhook, tokens Jira ou credenciais Slack em manifests, commits, tickets ou sumários do GitHub Actions. Não ative `set -x` no bootstrap.

### Decisão de provisionamento (ACP)

| Item | Decisão |
|---|---|
| Problema | O Passo 4 precisava de um caminho seguro para fornecer a chave ao exporter Datadog. |
| Estado anterior | O baseline do ACP-002 previa manter `DD_API_KEY` no OCI Vault; o bootstrap já sincronizava outros Secrets para Kubernetes. |
| Solução solicitada | Receber `DD_API_KEY` de GitHub Actions Secrets e sincronizar o valor somente para `datadog-secret` no namespace `observability`. |
| Impacto | O workflow e seu ambiente de execução passam a fazer parte do limite de confiança da chave. A atualização no cluster acontece somente em nova execução do bootstrap; não há rotação contínua. O valor não fica no Git nem é enviado ao OCI Vault por esta implementação. |
| Alternativa | Manter a chave no OCI Vault e adicionar ao bootstrap a leitura/sincronização do Vault, conforme o baseline original. |
| Trade-off | GitHub Secrets simplifica a entrega solicitada e mantém a chave fora do código, mas não centraliza o ciclo de vida da chave no OCI Vault. A Secret Kubernetes resultante continua sendo sensível. |
| Validação | Validar o workflow e o script localmente, renderizar o Kustomize e validar a configuração do Collector sem usar uma chave real nem acessar o OKE. |
| Aprovação | A origem GitHub Actions Secrets foi explicitamente solicitada para este escopo. |

Uma mudança futura para OCI Vault deve revisar o fluxo de credenciais e sua autorização antes de ser implementada.

## 3. Datadog APM, traces e Service Map

Após configurar a organização Datadog e a chave:

1. Confirme que o Collector `otel-collector` está ativo e que o exporter Datadog não registra falhas de configuração/autenticação. Não exponha os logs do Collector sem remover dados sensíveis.
2. Em APM, filtre pelos serviços `ngo-service`, `volunteer-service` e `donation-service`, pelo ambiente `oci-prod` e por uma janela com tráfego recente.
3. Abra traces de requisições HTTP de cada serviço e confira timestamps, status, duração e atributos de serviço. Os nomes de span HTTP mais comuns são normalizados pelo exporter para nomes de recurso estáveis.
4. Abra o Service Map e confirme os nós e arestas gerados pelos spans efetivamente recebidos. Não conclua que uma dependência está instrumentada apenas porque existe no diagrama de arquitetura.
5. Compare a ingestão de métricas Datadog com Prometheus. O exporter envia métricas em paralelo; Prometheus e Loki permanecem como backends locais. Logs OTLP continuam sendo enviados ao Loki, não ao Datadog.

### Cobertura de dependências atualmente instrumentada

| Serviço/dependência | Evidência disponível no código | Resultado esperado no APM |
|---|---|---|
| `ngo-service` -> PostgreSQL | Instrumentação HTTP Flask e `Psycopg2Instrumentor` | Spans HTTP e spans de chamadas Psycopg2 podem compor a trace e o Service Map. |
| `volunteer-service` -> DynamoDB | Instrumentação HTTP Flask e `BotocoreInstrumentor` | Spans HTTP e de operações DynamoDB podem compor a trace e o Service Map. |
| `donation-service` | Instrumentação HTTP Go com `otelhttp` | Traces HTTP do serviço; o código atual não instrumenta chamadas `database/sql` nem o cliente AWS SDK v1 do SQS. |
| PostgreSQL usado por `donation-service` | Não há instrumentação SQL no código atual | Não espere spans de dependência PostgreSQL desse serviço até que a instrumentação seja aprovada e implementada. |
| SQS usado por `donation-service` | A publicação é opcional e não há instrumentação de spans do SDK SQS no código atual | Não espere uma aresta SQS no Service Map baseada em traces. Use a integração AWS/telemetria de filas para métricas de SQS; tracing do cliente exigiria alteração fora do escopo atual. |

Os três serviços não formam automaticamente uma única trace distribuída entre si. Uma trace ponta a ponta só pode ser correlacionada quando uma chamada real propaga o contexto W3C entre os componentes. Não altere `services/` como parte deste runbook.

## 4. Watchdog e detecção de anomalias

1. Confirme primeiro traces e serviços com tráfego em APM. Watchdog depende de telemetria suficiente; uma ausência de sinal não é evidência de saúde.
2. Na organização Datadog, verifique Watchdog e seus insights para anomalias de latência, erros e comportamento de serviços. Habilite os recursos disponíveis no plano/trial da organização, respeitando limites e retenção.
3. Crie ou ajuste monitores para anomalias de latência e taxa de erros usando `service`, `env` e severidade. Mantenha os SLOs existentes como referência: `donation-service` disponibilidade de 99,9% e latência p95 de até 500 ms na janela de 24 horas.
4. Configure a deduplicação por serviço e identificador do monitor para evitar múltiplos incidentes abertos para o mesmo evento.
5. Valide o monitor com um teste controlado que não provoque falha em produção. Registre o alerta, o horário UTC e o ticket criado.

O Watchdog complementa os alertas Prometheus; não substitui os SLOs, o Alertmanager nem a validação de saúde executada pelo self-healing.

## 5. Ciclo de incidente: Datadog -> JSM -> Slack

### 5.1 Preparação externa

1. Ative a integração Datadog com Jira Service Management usando o mecanismo de autenticação aprovado pela organização. Restrinja a conta de integração ao projeto e às ações de incidente necessárias.
2. Configure um tipo de issue/incidente e campos para serviço, ambiente, severidade, identificador do monitor, link do monitor e chave de deduplicação.
3. Configure a automação Datadog para abrir ou atualizar o incidente JSM quando um Watchdog insight acionável ou monitor atingir a condição acordada. A atualização deve deduplicar pelo identificador do alerta/monitor e serviço.
4. Habilite a integração Slack no JSM e configure uma regra Jira Automation para notificar o canal de operação quando o incidente for criado ou tiver mudança de severidade/estado. Use a integração gerenciada, sem armazenar um webhook privado neste repositório.
5. Inclua nos avisos Slack o identificador do incidente e o link do ticket como referência canônica para a discussão e a trilha de auditoria.

### 5.2 Tratamento, self-healing e encerramento

1. O evento Datadog cria/atualiza o incidente no JSM com serviço, ambiente, severidade, horário UTC, monitor e evidência relevante.
2. O JSM notifica os stakeholders no canal Slack configurado. A investigação e as decisões ficam registradas no ticket.
3. Para um alerta elegível à autorrecuperação, o Alertmanager pode iniciar o workflow existente de self-healing. A execução valida o serviço, reinicia o Deployment e registra o resultado e o MTTR no GitHub Actions Job Summary.
4. Associe a execução ao ticket usando o identificador do incidente e o link da execução do GitHub Actions. Até que uma automação de callback autenticada seja configurada entre GitHub Actions e JSM, faça essa associação manualmente no ticket; o workflow atual não recebe nem atualiza uma chave JSM.
5. Verifique a recuperação por réplicas prontas, endpoint `/health`, ausência do alerta e retorno dos SLIs. O self-healing não substitui a confirmação do responsável pelo incidente.
6. Atualize o ticket com ação executada, resultado, links para o alerta/traces e janela de impacto. Resolva/encerre o incidente conforme o processo JSM e a política de comunicação da organização.

Para automatizar o passo 4, é necessário definir e aprovar o contrato de correlação, o mecanismo de callback e credenciais JSM de escopo mínimo. Não use uma chave Datadog como credencial Jira nem inclua esses tokens em logs.

## 6. Template padrão de post-mortem

Copie o modelo para o registro autorizado do incidente. Use UTC em toda a linha do tempo e não inclua credenciais ou dados pessoais.

### Resumo Executivo

- Incidente/ticket:
- Serviço(s) afetado(s):
- Severidade:
- Início e fim (UTC):
- Resumo do impacto e estado atual:

### Linha do Tempo UTC

| Horário UTC | Evento, evidência ou decisão | Responsável |
|---|---|---|
|  |  |  |

### Causa Raiz

- Causa técnica confirmada:
- Fatores contribuintes:
- Evidências (monitor, trace, logs sanitizados):
- Hipóteses descartadas:

### Impacto nos SLIs e Error Budget do `donation-service`

- Janela analisada (UTC):
- Disponibilidade observada vs. SLO de 99,9%:
- Error budget de disponibilidade consumido:
- Latência p95 observada vs. SLO de 500 ms:
- Error budget de latência consumido:
- Serviços/usuários e duração do impacto:
- Se não houver amostras, registrar “sem dados suficientes”; não assumir SLI de 100%.

### Ações de Mitigação e Self-Healing

- Ação manual ou automatizada:
- Workflow/run ID e link:
- Réplicas antes/depois:
- Resultado do endpoint `/health`:
- MTTR:
- Incidente associado e verificação de encerramento:

### Ações Preventivas

| Ação | Prioridade | Responsável | Prazo | Critério de conclusão |
|---|---|---|---|---|
|  |  |  |  |  |

### Aprendizados e comunicação

- O que funcionou:
- O que dificultou a resposta:
- Mudanças em monitores/runbooks:
- Comunicação aos stakeholders e horário UTC:
