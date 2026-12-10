# sthackton-multicloud — Ecossistema Cloud-Native, SRE, FinOps e Disaster Recovery

## 1. Visão Geral e Contexto Acadêmico

SolidaryTech é uma plataforma sem fins lucrativos que conecta ONGs a doadores e voluntários em todo o Brasil. Este repositório reúne a implementação do Tech Challenge (Hackathon Fase 5 — POS TECH), cujo objetivo é comprovar maturidade operacional, financeira e de resiliência em nuvem aplicando práticas de DevOps, SRE, FinOps, Segurança, ITSM/AIOps e Disaster Recovery.

Diretriz central: toda a infraestrutura e entrega de software seguem automação declarativa (IaC e GitOps), sem provisionamento manual em console ou deploys manuais via `kubectl`.

 ## Serviços

| Serviço | Tecnologia | Porta (container/local) | Endpoints | Persistência |
|---|---|---:|---|---|
| `ngo-service` | Python / Flask | `8081` / `8080` | `GET /health`, `GET /ngos`, `POST /ngos` | PostgreSQL |
| `donation-service` | Go / `net/http` | `8082` / `8082` | `GET /health`, `GET /donations`, `POST /donations` | PostgreSQL; publicação opcional no AWS SQS |
| `volunteer-service` | Python / Flask | `8083` / `8081` | `GET /health`, `POST /volunteers`, `GET /volunteers/<ngo_id>` | AWS DynamoDB |

O `donation-service` marca as doações como `APPROVED` por meio de uma simulação de gateway de pagamento. O SQS só é ativado quando `AWS_SQS_URL` e `AWS_REGION` estão configuradas. O endpoint de voluntários consulta a tabela DynamoDB usando uma operação `Scan`.

Os endpoints `/health` retornam o estado básico do processo; não substituem verificações de prontidão das dependências.

## Configuração

Os serviços leem variáveis do ambiente. O fluxo Docker Compose usa o `.env.example` da raiz como base para criar `.env` localmente; o script de desenvolvimento não substitui um `.env` existente.

| Variável | Serviço | Uso |
|---|---|---|
| `DATABASE_URL` | `ngo-service`, `donation-service` | Obrigatória; URL de conexão com PostgreSQL |
| `AWS_DYNAMODB_TABLE` | `volunteer-service` | Obrigatória; nome da tabela DynamoDB |
| `AWS_REGION` | `volunteer-service` | Região AWS; o código usa `us-east-1` se não informada |
| `AWS_ENDPOINT_URL` | `volunteer-service` | Endpoint opcional do SDK; usado localmente para conectar ao DynamoDB Local |
| `AWS_SQS_URL` | `donation-service` | URL da fila SQS; junto com `AWS_REGION`, habilita a integração |
| `AWS_REGION` | `donation-service` | Obrigatória para habilitar a integração com SQS |
| `PORT` | Todos | Porta HTTP; cada serviço usa a porta padrão indicada acima |

As credenciais `local` do `.env.example` são valores fictícios para uso exclusivo com DynamoDB Local. Não use esses valores em ambientes AWS nem armazene credenciais reais no repositório. `AWS_ENDPOINT_URL` não é definido em produção, preservando o endpoint padrão do SDK.

Os scripts [`services/ngo-service/db/init.sql`](./services/ngo-service/db/init.sql) e [`services/donation-service/db/init.sql`](./services/donation-service/db/init.sql) criam as respectivas tabelas PostgreSQL. O Compose executa esses scripts ao inicializar um volume PostgreSQL vazio. `volunteer-service`, não `donation-service`, usa a tabela DynamoDB `solidarytech-volunteers`; localmente o Compose cria a chave `volunteer_id` como string. Não há definição de tabela DynamoDB nos módulos Terraform atuais em `infra/`.

## Desenvolvimento local

O ambiente Docker Compose sobe os três serviços, PostgreSQL e DynamoDB Local sem collector ou backend de observabilidade. Requer Docker Engine com Compose v2, Bash e `curl`.

```bash
./scripts/dev-local.sh up
./scripts/dev-local.sh smoke-test
./scripts/dev-local.sh logs
./scripts/dev-local.sh down
```

As portas HTTP locais são 8080 (`ngo-service`), 8081 (`volunteer-service`) e 8082 (`donation-service`). `./scripts/dev-local.sh reset` para os serviços e remove os volumes; execute `up` depois para recriar os bancos vazios. Consulte [`docs/local-development.md`](./docs/local-development.md) para configuração, endpoints, persistência e testes.

`up` constrói uma vez com `--quiet-pull` e cache local Buildx/BuildKit; `smoke-test` só verifica serviços já iniciados. No CI, o Compose faz um único build local antes do smoke test, sem exportar imagens como arquivos entre jobs. DynamoDB Local usa um healthcheck TCP executado por Java e o initializer aguarda a API do DynamoDB responder antes de criar a tabela.

## Containers e CI

Há um Dockerfile em cada diretório de serviço. O workflow [`ci-apps.yml`](./.github/workflows/ci-apps.yml) é acionado por alterações nos serviços/workflows em `master`, por pull requests para `master` ou manualmente (`workflow_dispatch`). Ele identifica quais serviços precisam ser processados e chama o workflow reutilizável [`_reusable-ci-devsecops.yml`](./.github/workflows/_reusable-ci-devsecops.yml).

Antes de qualquer build, scan ou publicação, o `ci-apps.yml` executa `unit-and-static-validation` (pytest nos dois serviços Python, `go test -race`, `bash -n`, validação do Compose e build Kustomize) e `local-compose-integration` (um build dos containers e smoke test). Os três jobs de serviço continuam sob `Scope Discovery`, mas só iniciam quando ambos os gates passam. Os testes unitários vivem neste workflow; o reutilizável mantém lint, SAST/SCA, build, scan e publicação.

Todos os workflows, inclusive os reutilizáveis, escrevem um resumo final com status de jobs/etapas e orientação para localizar falhas nos logs. O Compose usa Java para o healthcheck TCP do DynamoDB Local; o initializer aguarda a API responder antes de criar a tabela.

O pipeline configura:

- Go: `go test -race`; o workflow reutilizável também executa `go vet` e `golangci-lint`.
- Python: `pytest` e verificações selecionadas do Flake8.
- Segurança: gosec para Go, Bandit para Python e Trivy para vulnerabilidades/secrets em arquivos e imagens, bloqueando achados CRITICAL.
- Container: build e scan da imagem `linux/arm64`; em `push` para `master` e em `workflow_dispatch`, publica no OCIR imagens multi-arch (`linux/arm64` e `linux/amd64`) com a tag canônica do SHA completo e também `latest`, usando cache GHA; pull requests apenas constroem e analisam a imagem ARM64.

O workflow de publicação usa as credenciais OCI configuradas como secrets do GitHub Actions (`OCI_TENANCY_OCID`, `OCI_USER_OCID`, `OCI_FINGERPRINT`, `OCI_PRIVATE_KEY` e `OCI_COMPARTMENT_OCID`). O Vault e o Auth Token `solidarytech-ocir-token` são provisionados pelo preflight do workflow de infraestrutura, não pelo CI de aplicações. Durante a publicação, o runner lê o token do Vault somente para o login via `--password-stdin`; o pipeline `ci-apps.yml` não acessa OKE/Kubernetes, não instala charts e não provisiona infraestrutura. Pull requests apenas constroem e analisam as imagens.

O workflow manual [`smoke-and-chaos.yml`](./.github/workflows/smoke-and-chaos.yml) é separado do CI de aplicações. `smoke-and-apm` descobre o LoadBalancer, verifica `/health` por `kubectl port-forward` e envia GET/POST pelos paths do Ingress para gerar tráfego no pipeline OTel/Datadog. Os POSTs deixam registros de demonstração nos bancos e podem emitir eventos SQS; use um número de ciclos controlado (padrão 15, máximo 50). `chaos-self-healing` exige a confirmação literal `yes`, escala temporariamente um Deployment para zero, espera até seis minutos pelo Alertmanager e pelo workflow `self-healing.yml`, e executa fallback de restauração para a contagem original. Ele libera TCP/6443 somente para o IPv4 temporário do runner e tenta revogar a regra ao final. O workflow não lê nem exibe a chave Datadog; apenas verifica se o Secret existe. Execute-o somente com autorização operacional e janela aprovada.

Em `push` para `master` e em `workflow_dispatch`, o job `update-gitops-manifests` roda após os builds/publicações, atualiza somente os serviços bem-sucedidos em `k8s/overlays/oci-prod/kustomization.yaml` com o SHA completo e faz `git pull --rebase origin master` antes do commit/push. O commit usa a mensagem `chore(gitops): update image tags to <sha-curto> [skip ci]`; ArgoCD observa a mudança no Git e reconcilia os Deployments com imagens rastreáveis pelo commit. Testes unitários isolados cobrem os handlers; o smoke test Compose cobre criação/listagem local, sem substituir testes de integração contra serviços externos.

## Kubernetes e Kustomize

Os recursos estão organizados em `k8s/base/` (Namespace, Deployments e Services `ClusterIP`) e `k8s/overlays/oci-prod/` (ConfigMap, Job de inicialização PostgreSQL, Ingress e configuração das imagens OCIR). Todas as referências de imagem são qualificadas com registry: o Job usa `docker.io/library/postgres:15-alpine` e os serviços usam `gru.ocir.io/grqecn36frj4/solidarytech/`; o overlay fixa as tags publicadas. Os Deployments usam probes HTTP em `/health`, `imagePullPolicy: IfNotPresent`, limites enxutos e `revisionHistoryLimit: 0` para remover ReplicaSets inativos após atualizações; o rollback de versões deve ser feito a partir do Git. As imagens dos serviços suportam workers ARM64 e x86_64. O Job conecta primeiro ao database administrativo `postgres`, cria `ngos` e `donations` de forma idempotente e então aplica os scripts SQL versionados em `services/` nos respectivos bancos. As definições de tabela usam `IF NOT EXISTS` e o seed de ONGs usa `ON CONFLICT DO NOTHING`, permitindo reaplicações.

A Application [`k8s/argocd/solidarytech-oci-prod.yaml`](./k8s/argocd/solidarytech-oci-prod.yaml) aponta para o overlay de produção e habilita sincronização automática, pruning e self-heal. O workflow manual [`gitops-oke-bootstrap.yml`](./.github/workflows/gitops-oke-bootstrap.yml) inicializa o backend remoto apenas para ler os outputs `oke_cluster_id`, `postgres_private_ip` e `postgres_admin_username`; se o OKE não estiver provisionado, orienta executar primeiro `infra-oci-lifecycle.yml` com `apply`. O script [`infra/scripts/oci-oke-gitops-bootstrap.sh`](./infra/scripts/oci-oke-gitops-bootstrap.sh) recebe esses valores, valida o cluster pelo ID e estado `ACTIVE`, verifica `/readyz` e aguarda nós `arm64` ou `amd64` em estado `Ready` antes de instalar/atualizar ArgoCD e Traefik via Helm e aplicar a Application. Ele lê os secrets `solidarytech-ocir-token` e `solidarytech-postgres-password` do OCI Vault e cria/atualiza, de forma idempotente, no namespace `solidarytech`:

- `ocir-secret`, do tipo `kubernetes.io/dockerconfigjson`, para pull das imagens privadas no OCIR.
- `solidarytech-db-secret`, com `POSTGRES_HOST`, `POSTGRES_PORT`, `POSTGRES_USER`, `POSTGRES_PASSWORD`, `NGO_DATABASE_URL` e `DONATION_DATABASE_URL`.
- `solidarytech-aws-credentials`, sincronizado pelo workflow a partir dos GitHub Secrets `AWS_ACCESS_KEY_ID` e `AWS_SECRET_ACCESS_KEY`, com `AWS_SESSION_TOKEN` opcional.

O Secret de pull usa o mesmo registry `gru.ocir.io` das imagens, é associado à ServiceAccount `default` e está declarado nos três Deployments. O Auth Token é lido do Vault durante o bootstrap; seus valores não são armazenados nos manifests ou impressos nos logs. A atualização dos Secrets ocorre em cada execução do bootstrap; não há ainda um controlador de rotação contínua independente do pipeline. O Ingress usa a classe `traefik`; o bootstrap instala o chart oficial `traefik/traefik` com uma réplica e requests de `100m`/`128Mi`. O painel ArgoCD é publicado diretamente pelo Traefik em `/argocd`, sem exigir port-forward. O preflight cria `solidarytech-argocd-admin-password` no OCI Vault somente quando ausente, preservando a senha entre execuções e ciclos de infraestrutura; o bootstrap mantém apenas o hash bcrypt no Secret Kubernetes e remove `argocd-initial-admin-secret`. O Job Summary do workflow fornece a URL, o comando OCI para recuperar a senha localmente e os comandos `curl` dos endpoints de saúde; senha e hash não são exibidos nos logs nem no sumário.

O `gitops-oke-bootstrap.yml` exige os GitHub Secrets `AWS_ACCESS_KEY_ID` e `AWS_SECRET_ACCESS_KEY`; `AWS_SESSION_TOKEN` é opcional para credenciais temporárias. O workflow grava os valores somente no Secret Kubernetes `solidarytech-aws-credentials`, sem incluí-los em manifests, logs ou summaries, e reinicia `volunteer-service` após sincronizá-los. A região `us-east-1` e o nome da tabela `solidarytech-volunteers` vêm do ConfigMap. O bootstrap valida ou cria a tabela de forma idempotente, com chave de partição `volunteer_id` do tipo String e cobrança `PAY_PER_REQUEST`. As credenciais precisam permitir `dynamodb:DescribeTable` e `dynamodb:CreateTable` no bootstrap, além de `dynamodb:PutItem` e `dynamodb:Scan` para o serviço. O Ingress Traefik consolida o tráfego externo. Como os arquivos SQL do `configMapGenerator` ficam fora da pasta do overlay, a renderização local requer `kustomize build --load-restrictor LoadRestrictionsNone k8s/overlays/oci-prod`; execute essa opção apenas para este repositório confiável. A renderização não aplica recursos ao cluster.

## Infraestrutura como Código (IaC) e Automação OCI

A camada de infraestrutura na Oracle Cloud Infrastructure (`sa-saopaulo-1`) está organizada de forma modular em `infra/`:

Os três fluxos têm responsabilidades separadas: `infra-oci-lifecycle.yml` gerencia o ciclo Terraform, `gitops-oke-bootstrap.yml` lê o state e configura ArgoCD/Traefik/Secrets no OKE sob demanda, e `ci-apps.yml` valida/publica imagens e atualiza somente os manifests Git. O CI de aplicações não recebe credenciais Kubernetes nem permissões para acessar o cluster.

- `infra/scripts/oci-state-preflight.sh`: script idempotente executado antes do `terraform init` para validar ou criar o bucket privado e versionado de estado remoto (`solidarytech-tfstate-prod`) no Object Storage.
- `infra/scripts/oci-secrets-preflight.sh`: bootstrap idempotente e persistente do OCI Vault `solidarytech-vault-prod`, da Master Key AES-256/SOFTWARE, do segredo da senha do banco e do Auth Token do OCIR (`solidarytech-ocir-token`); esses recursos ficam fora do ciclo de `terraform destroy`.
- `infra/modules/oci/network/`: módulo de rede contendo VCN (`10.0.0.0/16`), Internet Gateway, NAT Gateway, Service Gateway, tabelas de roteamento, Security Lists (incluindo regras de registro de workers OKE em `TCP/6443`, `TCP/12250` e `ICMP 3/4`) e sub-redes isoladas (`public-lb`, `private-oke` e `private-db`).
- `infra/modules/oci/oke/`: módulo de computação contendo cluster OKE (`BASIC_CLUSTER`, Kubernetes `v1.36.4`) e Node Pool com variáveis `worker_shape`, `worker_ocpus` e `worker_memory_gb`; o padrão é `VM.Standard.A1.Flex` ARM64, 2 OCPUs e 12 GB. As imagens Oracle Linux 8 são selecionadas conforme a arquitetura, excluindo imagens GPU. Os shapes homologados são A1/A2, E3/E4 e Standard3 Flex. A tag `CapacityMode` identifica A1 como `always-free-arm64` e os demais como `ondemand-fallback`. A configuração retira os repositórios OCIR do gerenciamento Terraform; no próximo `apply`, o bloco `removed` os desassocia do state sem excluí-los da OCI, e os outputs preservam seus nomes para referência.
- `infra/modules/oci/postgres/`: módulo do OCI Database with PostgreSQL, com padrão `PostgreSQL.VM.Standard.E5.Flex` na sub-rede privada `10.0.3.0/24`, credencial `VAULT_SECRET` e acesso ao banco restrito à sub-rede do OKE (`10.0.2.0/24`) em `TCP/5432`.
- `infra/environments/oci-prod/`: composição do ambiente principal (`main.tf`, `iam.tf`, `variables.tf`, `outputs.tf`, `versions.tf`) utilizando o backend nativo `backend "oci"` (Terraform `1.12.0+`).
- `.github/workflows/infra-oci-lifecycle.yml` e `.github/workflows/_reusable-terraform.yml`: PRs em `infra/**` fazem validações read-only do backend/Vault e executam somente `plan`; `workflow_dispatch` permite `plan`, `apply` e `destroy`. Um `apply` tenta A1 2/12, A1 1/8, E4 2/12, E3 2/12 e Standard3 2/12 em ordem de custo, sem plano congelado entre candidatos. `allow_paid_fallback` (padrão `true`) habilita a progressão automática para shapes sob demanda; `false` restringe aos candidatos Always Free. Somente indisponibilidade/cota no Node Pool permite taint e retry; outros erros interrompem a execução. O resumo registra candidato, imagem e aviso FinOps. O grupo de concorrência `oci-infra-lifecycle` serializa execuções. Antes do destroy, o workflow usa `oke_cluster_id` do Terraform State e, se o cluster estiver `ACTIVE`, libera temporariamente o IPv4 do runner em TCP/6443 na Security List `solidarytech-sl-public-lb`, remove regras temporárias órfãs e configura o kubeconfig com permissão `600`. Em seguida, remove o release Helm `traefik`; um `trap` de saída revoga as regras temporárias mesmo se a remoção falhar, antes que o job prossiga para o `terraform destroy`. `ingress-nginx` permanece apenas para compatibilidade.
- Após a demonstração, use `action=apply` com `allow_paid_fallback=false` para tentar retornar ao A1 sem incorrer em fallback pago; se A1 não tiver capacidade, o workflow falha sem tentar E4/E3/Standard3. Para remover o ambiente, use `action=destroy`. E4/E3/Standard3 são shapes sob demanda e podem gerar custos; consulte o [guia de capacidade e fallback OKE](./docs/oci_oke_argocd.md#7-capacidade-dos-worker-nodes-e-fallback-automático) e destrua ambientes ociosos.
- `infra/scripts/oci-oke-gitops-bootstrap.sh`: bootstrap idempotente de ArgoCD, Traefik, Secrets do namespace e Application GitOps no OKE.
- `.github/workflows/gitops-oke-bootstrap.yml`: workflow manual separado para obter os outputs do Terraform, validar prontidão do OKE e executar o bootstrap; antes do bootstrap, remove regras temporárias órfãs de execuções anteriores e libera o IPv4 efêmero do runner em TCP/6443 na Security List `solidarytech-sl-public-lb`, identificando a regra pela execução. O step `if: always()` revoga a regra atual e qualquer regra temporária remanescente. Com a allow-list administrativa Terraform vazia (padrão), a API pública do Kubernetes não permanece aberta à internet fora dessa janela; o sumário informa cluster, endpoint do Load Balancer Traefik e estado da Application.

## Estado do projeto

### Presente no repositório

- Código dos três microsserviços (`ngo-service`, `donation-service`, `volunteer-service`) com endpoints básicos de saúde e operação.
- Dockerfiles com suporte a `linux/arm64` e `linux/amd64` e arquivos de dependências.
- Scripts SQL iniciais para os bancos PostgreSQL dos serviços de ONGs e doações.
- Pipeline de CI e DevSecOps (`ci-apps.yml` e `_reusable-ci-devsecops.yml`) publicando no OCIR imagens multi-arch dos serviços com tag canônica do SHA completo e `latest`, além de executar detecção seletiva de alterações (`Scope Discovery`), linters, análise estática de segurança (gosec, Bandit, Trivy) e scan de imagens.
- Base Kustomize em `k8s/base/` e overlay `k8s/overlays/oci-prod/` com Namespace, Deployments com probes, Services, Job de inicialização PostgreSQL, ConfigMap e Ingress Traefik, usando o namespace OCIR da tenancy.
- Application ArgoCD em `k8s/argocd/solidarytech-oci-prod.yaml` e bootstrap via Helm para ArgoCD e Traefik, com sincronização idempotente dos Secrets do OCI Vault para o namespace `solidarytech` durante cada execução.
- Job `update-gitops-manifests` no `ci-apps.yml` para atualizar apenas os serviços publicados com tags SHA completo e registrar a mudança por commit em `master` com `[skip ci]`; o CI de aplicações não acessa o cluster.
- Workflow manual `gitops-oke-bootstrap.yml` e bootstrap por outputs oficiais do Terraform; o comportamento em ambiente OCI/OKE não foi executado nesta validação local.
- Passo 1 de Observabilidade & SRE (ACP-002) configurado no repositório e validado localmente; a implantação/validação live no OKE não foi confirmada. O ambiente `oci-prod` configura um Node Pool ARM64 `VM.Standard.A1.Flex` por padrão, com 1 nó, 2 OCPUs, 12 GB de RAM e boot volume de 50 GB; o fallback pago pode ser tentado automaticamente após as opções Always Free quando `allow_paid_fallback=true` (padrão). A Application `k8s/argocd/solidarytech-observability-oci.yaml` gerencia `kube-prometheus-stack` `93.11.0`, Loki `7.7.0` em modo SingleBinary e Alloy `1.16.0`, com versões fixadas e sem PVCs. Prometheus e Loki usam `emptyDir` de 4 GiB e retenção de 2 dias e 48 horas, respectivamente; Grafana usa dados efêmeros limitados a 1 GiB e Alloy guarda posições em `emptyDir` de 512 MiB. O Alertmanager foi ativado na Etapa 3A com limites FinOps e armazenamento não persistente; as regras padrão do chart continuam desativadas. Traefik `43.0.0` expõe métricas na porta 9100, descobertas por `ServiceMonitor`; Grafana é publicado em `/grafana`. O dashboard `SolidaryTech - Observability Overview` cobre saúde e consumo do cluster/serviços, tráfego Traefik, métricas RED por serviço, SLOs do `donation-service` e logs OTLP do Loki. Consulte o [guia de arquitetura e uso da observabilidade](./docs/observability-architecture-and-usage.md).
- Passo 2 de Observabilidade & SRE (ACP-002) configurado no repositório e validado localmente (testes unitários Python e Go, renderização Kustomize); a validação live no OKE não foi executada. OpenTelemetry Collector `0.114.0` no namespace `observability` e instrumentação OTLP HTTP/Protobuf de traces, métricas e logs nos três microsserviços; `datadog/connector` gera métricas APM `trace.*` a partir dos traces e encaminha os traces ao exporter Datadog. Os logs de aplicação de `solidarytech` seguem para o Loki exclusivamente via OTLP. Consulte as seções 8 e 9 do [guia de observabilidade](./docs/observability-architecture-and-usage.md).
- Passo 3 de Observabilidade & SRE (Etapas 3A e 3B) implementado e validado localmente: recording rules RED/SLO, alertas HTTP 5xx e réplicas indisponíveis, Alertmanager enviando `repository_dispatch`, workflow de self-healing com allowlist, abertura/revogação temporária de TCP/6443, validação do rollout e endpoint `/health`, e PAT opcional sincronizado do OCI Vault. Nenhum workflow foi executado contra o OKE; a validação live não foi realizada. Consulte a seção 10 do [guia de observabilidade](./docs/observability-architecture-and-usage.md).
- Passo 4 de Observabilidade & SRE (ACP-002) implementado no repositório: o `datadog/connector` deriva métricas APM `trace.*` dos traces e o Collector exporta traces e métricas ao Datadog em paralelo a Prometheus/Loki; `DD_API_KEY` é recebido como GitHub Actions Secret e sincronizado ao Secret Kubernetes `datadog-secret`, com `DD_SITE` opcional. O runbook documenta validação de APM/Service Map/Watchdog e o ciclo ITSM com Jira Service Management e Slack. A implantação no OKE e as integrações nas contas externas não foram executadas nem validadas. Consulte o [guia de observabilidade](./docs/observability-architecture-and-usage.md) e o [runbook ITSM/AIOps](./docs/itsm-aiops-postmortem-runbook.md).
- Preflight automatizado de estado remoto (`infra/scripts/oci-state-preflight.sh`) com bucket `solidarytech-tfstate-prod` validado na OCI.
- Bootstrap idempotente e persistente do OCI Vault, Master Key, segredo de senha PostgreSQL e Auth Token OCIR (`infra/scripts/oci-secrets-preflight.sh`), executado pelo workflow de infraestrutura; o CI de aplicações apenas consome o token existente para publicar imagens.
- Módulos OCI de rede (`infra/modules/oci/network`) e Kubernetes/Registry (`infra/modules/oci/oke`), política IAM de serviço (`iam.tf`) e composição `infra/environments/oci-prod` validados via `terraform apply` e `terraform destroy` no GitHub Actions.
- Módulo PostgreSQL gerenciado (`infra/modules/oci/postgres`); conectividade privada entre OKE ARM64 (`10.0.2.0/24`) e PostgreSQL (`10.0.3.0/24:5432`) validada.
- Workflows de ciclo de vida da infraestrutura OCI (`infra-oci-lifecycle.yml` e `_reusable-terraform.yml`) com sumário de execução.
- Regras de governança de engenharia em [`AGENTS.md`](./AGENTS.md).

### Planejado ou pendente de validação externa

- Camada Terraform da AWS (`infra/modules/aws` e `infra/environments/aws-dr`) para SQS/DLQ, DynamoDB e Warm Standby.
- Configuração e validação live das integrações Datadog, Jira Service Management e Slack, incluindo a associação automatizada de execuções de self-healing aos incidentes.
- Rotação contínua dos Secrets sem nova execução do bootstrap.
- Testes automatizados funcionais dos microsserviços.
- AIOps avançado e validação de Disaster Recovery.

