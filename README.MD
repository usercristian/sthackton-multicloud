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

Os scripts [`services/ngo-service/db/init.sql`](./services/ngo-service/db/init.sql) e [`services/donation-service/db/init.sql`](./services/donation-service/db/init.sql) criam as respectivas tabelas PostgreSQL. O Compose executa esses scripts ao inicializar um volume PostgreSQL vazio. `volunteer-service`, não `donation-service`, usa a tabela DynamoDB `solidarytech-volunteers`; localmente o Compose cria a chave `volunteer_id` como string, e a definição declarativa em nuvem reside em `infra/modules/aws/dynamodb/`.

## Desenvolvimento local

O ambiente Docker Compose destina-se exclusivamente à execução local na máquina do desenvolvedor e sobe os três microsserviços, PostgreSQL e DynamoDB Local (sem collector ou backend de observabilidade e sem credenciais reais). Requer Docker Engine com Compose v2; os scripts auxiliares usam Bash e `curl`.

Para subir diretamente após clonar o repositório (usando os valores placeholder/dummy locais definidos em `docker-compose.yml` e `.env.example`):

```bash
cp -n .env.example .env
docker compose up --build
```

Ou utilizando o script auxiliar para operar e executar o smoke test local:

```bash
./scripts/dev-local.sh up
./scripts/dev-local.sh smoke-test
./scripts/dev-local.sh logs
./scripts/dev-local.sh down
```

As portas HTTP locais são 8080 (`ngo-service`), 8081 (`volunteer-service`) e 8082 (`donation-service`). `./scripts/dev-local.sh reset` para os serviços e remove os volumes; execute `up` depois para recriar os bancos vazios. Consulte [`docs/local-development.md`](./docs/local-development.md) para configuração, endpoints, persistência e testes.

DynamoDB Local usa um healthcheck TCP executado por Java e o initializer aguarda a API do DynamoDB responder antes de criar a tabela `solidarytech-volunteers`. No GitHub Actions, o Docker Compose não é subido no runner: apenas a sintaxe do arquivo (`docker compose --env-file .env.example config -q`) é validada estaticamente.

## Containers e CI

Há um Dockerfile em cada diretório de serviço. O workflow [`ci-apps.yml`](./.github/workflows/ci-apps.yml) é acionado por alterações nos serviços, manifests ou workflows em `master`, por pull requests para `master` ou manualmente (`workflow_dispatch`). Ele executa `Unit Tests` (pytest nos dois serviços Python, `go test -race`, `bash -n`, validação estática do Compose e build Kustomize dos dois overlays) e `Scope Discovery` em paralelo; em seguida aciona o workflow reutilizável [`_reusable-ci-devsecops.yml`](./.github/workflows/_reusable-ci-devsecops.yml) (Linter, SAST & SCA e Build & Push no GHCR) apenas para os serviços selecionados, atualiza os overlays em `Update GitOps` e publica um único resumo consolidado final em `Resumo CI/CD`.

O pipeline configura:

- Go: `go test -race`; o workflow reutilizável também executa `go vet` e `golangci-lint`.
- Python: `pytest` e verificações selecionadas do Flake8.
- Segurança: gosec para Go, Bandit para Python e Trivy para vulnerabilidades/secrets em arquivos e imagens, bloqueando achados CRITICAL.
- Container: build e scan da imagem `linux/arm64` com tag `sha-<commit>`; em `push` para `master` e em `workflow_dispatch`, publica no GitHub Container Registry (`ghcr.io`) imagens multi-arch (`linux/amd64` e `linux/arm64`) com tag imutável `sha-<commit>` e digest SHA-256 (sem `latest`), usando cache GHA; pull requests apenas constroem e analisam a imagem ARM64.

O workflow de publicação autentica no `ghcr.io` exclusivamente via `GITHUB_TOKEN` (com permissão `packages: write`), sem depender de credenciais OCI ou do OCIR. O pipeline `ci-apps.yml` não acessa OKE/Kubernetes, não instala charts e não provisiona infraestrutura. Pull requests apenas constroem e analisam as imagens.

O workflow consolidado [`dr-failover-and-chaos.yml`](./.github/workflows/dr-failover-and-chaos.yml) (com seletor único `operation`: `smoke-apm`, `chaos-self-healing` ou `failover-eks-to-oke`, além de `repository_dispatch` para o Alertmanager) é separado do CI de aplicações e reutiliza [`_reusable-smoke-validation.yml`](./.github/workflows/_reusable-smoke-validation.yml). `smoke-apm` descobre o LoadBalancer do OKE e envia 15 ciclos GET/POST pelos paths do Ingress para gerar tráfego no pipeline OTel/Datadog. `chaos-self-healing` escala temporariamente `donation-service` para zero, aguarda até seis minutos pelo Alertmanager e pelo consumidor `repository_dispatch` no próprio `dr-failover-and-chaos.yml`, e executa fallback de restauração para a contagem original. `failover-eks-to-oke` ativa a contingência no OKE Warm Standby e valida `/ngos`, `/donations` e `/volunteers/1`. Em todos os casos, TCP/6443 é liberado somente para o IPv4 temporário do runner e revogado em `if: always()`.

Em `push` para `master` e em `workflow_dispatch`, o job `Update GitOps` (`update-gitops-manifests`) roda após os builds/publicações, atualiza somente os serviços bem-sucedidos tanto em `k8s/overlays/oci-prod/kustomization.yaml` quanto em `k8s/overlays/aws-primary/kustomization.yaml` com o nome da imagem no GHCR, tag imutável `sha-<commit>` e digest `sha256:...`, fazendo `git pull --rebase origin master` antes do commit/push. O commit usa a mensagem `chore(gitops): update ghcr image refs to sha-<sha-curto> [skip ci]`; ArgoCD/GitOps observa a mudança no Git e reconcilia os Deployments com imagens rastreáveis e imutáveis. Ao final, o job único `Resumo CI/CD` publica a tabela consolidada de todas as etapas no `$GITHUB_STEP_SUMMARY`. Testes unitários isolados cobrem os handlers; o smoke test Compose fica disponível para validação local na máquina do desenvolvedor.

## Kubernetes e Kustomize

Os recursos estão organizados em `k8s/base/` (Namespace, Deployments e Services `ClusterIP`), `k8s/overlays/oci-prod/` (ConfigMap, Job de inicialização PostgreSQL, Ingress e referências imutáveis GHCR para OKE Warm Standby) e `k8s/overlays/aws-primary/` (ConfigMap com `deployment.environment=aws-primary`, Ingress Traefik, OpenTelemetry Collector minimalista encaminhando traces e métricas diretamente ao Datadog SaaS e referências imutáveis GHCR para o EKS primário). Todas as referências de imagem são qualificadas com registry: o Job usa `docker.io/library/postgres:15-alpine`, o OTel Collector usa `docker.io/otel/opentelemetry-collector-contrib:0.114.0` e os serviços usam `ghcr.io/usercristian/sthackton-multicloud/`; os overlays fixam as tags `sha-<commit>` e digests publicados, sem uso de `latest`. Os Deployments usam probes HTTP em `/health`, `imagePullPolicy: IfNotPresent`, limites enxutos e `revisionHistoryLimit: 0` para remover ReplicaSets inativos após atualizações; o rollback de versões deve ser feito a partir do Git. As imagens dos serviços suportam workers ARM64 e x86_64. O Job conecta primeiro ao database administrativo `postgres`, cria `ngos` e `donations` de forma idempotente e então aplica os scripts SQL versionados em `services/` nos respectivos bancos. As definições de tabela usam `IF NOT EXISTS` e o seed de ONGs usa `ON CONFLICT DO NOTHING`, permitindo reaplicações.

A Application [`k8s/argocd/solidarytech-oci-prod.yaml`](./k8s/argocd/solidarytech-oci-prod.yaml) aponta para o overlay de produção e habilita sincronização automática, pruning e self-heal. O workflow unificado [`gitops-multicloud-bootstrap.yml`](./.github/workflows/gitops-multicloud-bootstrap.yml) (disparo direto sem inputs, executando OKE e EKS em paralelo via `_reusable-k8s-bootstrap-oci.yml` e `_reusable-k8s-bootstrap-aws.yml`, sem nós `skipped` no grafo) inicializa o backend remoto OCI para ler os outputs `oke_cluster_id`, `postgres_private_ip` e `postgres_admin_username`, e executa [`infra/scripts/oci-oke-gitops-bootstrap.sh`](./infra/scripts/oci-oke-gitops-bootstrap.sh), que valida o cluster pelo ID e estado `ACTIVE`, verifica `/readyz` e aguarda nós `arm64` ou `amd64` em estado `Ready` antes de instalar/atualizar ArgoCD e Traefik via Helm e aplicar a Application. Ele lê os secrets do OCI Vault e os tokens de pull GHCR e cria/atualiza, de forma idempotente, no namespace `solidarytech`:

- `ghcr-secret`, do tipo `kubernetes.io/dockerconfigjson`, para pull das imagens no GitHub Container Registry (`ghcr.io`).
- `solidarytech-db-secret`, com `POSTGRES_HOST`, `POSTGRES_PORT`, `POSTGRES_USER`, `POSTGRES_PASSWORD`, `NGO_DATABASE_URL` e `DONATION_DATABASE_URL`.
- `solidarytech-aws-credentials`, sincronizado pelo workflow a partir das credenciais AWS Academy, sem incluir o conteúdo do INI nos manifests ou sumários.

O Secret de pull usa o registry `ghcr.io`, é associado à ServiceAccount `default` e está declarado nos três Deployments em `k8s/base/`. O bootstrap resolve o token GHCR na ordem: GitHub Secret `GHCR_READ_TOKEN`, secret opcional `solidarytech-ghcr-token` no OCI Vault ou `GITHUB_TOKEN` efêmero como fallback; nenhum valor é armazenado nos manifests ou impresso nos logs. A atualização dos Secrets ocorre em cada execução do bootstrap; não há ainda um controlador de rotação contínua independente do pipeline. O Ingress usa a classe `traefik`; o bootstrap instala o chart oficial `traefik/traefik` com uma réplica e requests de `100m`/`128Mi`. O painel ArgoCD é publicado diretamente pelo Traefik em `/argocd`, sem exigir port-forward. O preflight cria `solidarytech-argocd-admin-password` no OCI Vault somente quando ausente, preservando a senha entre execuções e ciclos de infraestrutura; o bootstrap mantém apenas o hash bcrypt no Secret Kubernetes e remove `argocd-initial-admin-secret`. O Job Summary do workflow fornece a URL, o comando OCI para recuperar a senha localmente e os comandos `curl` dos endpoints de saúde; senha e hash não são exibidos nos logs nem no sumário.

Para AWS Academy, configure o único GitHub Actions repository secret de autenticação AWS, chamado `AWS_CREDENTIALS`, colando nele diretamente o bloco INI baixado do Learner Lab:

```ini
[default]
aws_access_key_id=<AWS_ACCESS_KEY_ID>
aws_secret_access_key=<AWS_SECRET_ACCESS_KEY>
aws_session_token=<AWS_SESSION_TOKEN>
```

O parser seleciona `[default]` ou a primeira seção disponível, valida as chaves de acesso, mascara os valores e grava o arquivo temporário com permissão `600`; o arquivo é removido ao final mesmo em caso de falha. `aws_session_token` é lido quando presente. `AWS_CREDENTIALS` é o único secret de autenticação suportado: os secrets individuais não são usados. O conteúdo e os valores das credenciais não são escritos no `$GITHUB_STEP_SUMMARY` nem registrados intencionalmente nos logs. Como as credenciais do Learner Lab expiram, atualize o secret com o bloco recém-baixado antes de executar os workflows.

O bootstrap OKE em [`gitops-multicloud-bootstrap.yml`](./.github/workflows/gitops-multicloud-bootstrap.yml) usa essas credenciais para validar/criar a tabela e gravar somente as chaves AWS necessárias no Secret Kubernetes `solidarytech-aws-credentials`; depois reinicia `volunteer-service`. A região `us-east-1` e o nome da tabela `solidarytech-volunteers` vêm do ConfigMap. O bootstrap valida ou cria a tabela de forma idempotente, com chave de partição `volunteer_id` do tipo String e cobrança `PAY_PER_REQUEST`. As credenciais precisam permitir `dynamodb:DescribeTable` e `dynamodb:CreateTable` no bootstrap, além de `dynamodb:PutItem` e `dynamodb:Scan` para o serviço. O Ingress Traefik consolida o tráfego externo. Como os arquivos SQL do `configMapGenerator` ficam fora da pasta do overlay, a renderização local requer `kustomize build --load-restrictor LoadRestrictionsNone k8s/overlays/oci-prod`; execute essa opção apenas para este repositório confiável. A renderização não aplica recursos ao cluster.

## Infraestrutura como Código (IaC) e Automação Multicloud (OCI e AWS)

A camada de infraestrutura segue isolamento por provedor em `infra/` com tags FinOps padronizadas (`Project = "SolidaryTech"`, `Environment = "Production"`, `CostCenter = "NGO-Core"`). Os workflows em `.github/workflows/` são consolidados em 4 entrypoints principais e 6 módulos internos `_reusable-*.yml` com execução multi-stage e paralelismo (conforme seção 5.2 do [`AGENTS.md`](./AGENTS.md)):

| Entrypoint | Gatilho / Inputs | Módulos `_reusable-*.yml` | Execução Paralela / Multi-Stage |
|---|---|---|---|
| `ci-apps.yml` | Push/PR + `workflow_dispatch` (0 inputs) | `_reusable-ci-devsecops.yml` | Build/scan/push multi-arch no GHCR em paralelo para os 3 serviços e atualização dual-overlay |
| `infra-multicloud-lifecycle.yml` | PR (`plan`) + `workflow_dispatch` (1 input `action`: `apply`, `destroy-finops` ou `destroy-all`) | `_reusable-terraform-oci.yml`, `_reusable-terraform-aws.yml` | Grafo simétrico de 4 jobs independentes por nuvem (`AWS Data -> AWS EKS` e `OCI Data -> OCI OKE` em `apply`; ordem inversa em `destroy-finops` e `destroy-all`), sem nós duplicados `skipped` |
| `gitops-multicloud-bootstrap.yml` | `workflow_dispatch` direto (0 inputs) | `_reusable-k8s-bootstrap-oci.yml`, `_reusable-k8s-bootstrap-aws.yml` | Bootstrap completo de `OCI OKE` e `AWS EKS` em paralelo, sem nós `skipped` no grafo |
| `dr-failover-and-chaos.yml` | `repository_dispatch` + `workflow_dispatch` (1 input `operation`: `smoke-apm`, `chaos-self-healing`, `failover-eks-to-oke`) | `_reusable-smoke-validation.yml` | Consome Alertmanager self-healing ou executa validação HTTP/APM, chaos ou failover EKS -> OKE |

- `infra/scripts/oci-state-preflight.sh`: script idempotente executado antes do `terraform init` para validar ou criar o bucket privado e versionado de estado remoto (`solidarytech-tfstate-prod`) no Object Storage com tags padronizadas.
- `infra/scripts/oci-secrets-preflight.sh`: bootstrap idempotente e persistente do OCI Vault `solidarytech-vault-prod`, da Master Key AES-256/SOFTWARE e dos segredos persistentes (senha PostgreSQL, ArgoCD, Grafana e token legado); esses recursos ficam fora do ciclo de `terraform destroy`.
- `infra/modules/oci/network/`: módulo de rede contendo VCN (`10.0.0.0/16`), Internet Gateway, NAT Gateway, Service Gateway, tabelas de roteamento, Security Lists (incluindo regras de registro de workers OKE em `TCP/6443`, `TCP/12250` e `ICMP 3/4`) e sub-redes isoladas (`public-lb`, `private-oke` e `private-db`).
- `infra/modules/oci/oke/`: módulo de computação contendo cluster OKE (`BASIC_CLUSTER`, Kubernetes `v1.36.4`, papel Warm Standby na estratégia multicloud) e Node Pool com variáveis `worker_shape`, `worker_ocpus` e `worker_memory_gb`. O perfil padrão é `VM.Standard.A1.Flex` ARM64 (até 2 OCPUs e 12 GB no perfil Always Free adotado, sujeito à disponibilidade de capacidade na região `sa-saopaulo-1`). Os shapes `VM.Standard.A2.Flex`, `VM.Standard.E3.Flex`, `VM.Standard.E4.Flex` e `VM.Standard3.Flex` são sob demanda pagos (`CapacityMode=ondemand-fallback`). Não se deve assumir custo zero sem validação no OCI Cost Analysis, pois fallbacks sob demanda, PostgreSQL gerenciado, NAT Gateway e Load Balancers podem incorrer em cobrança. As imagens Oracle Linux 8 são selecionadas conforme a arquitetura, excluindo imagens GPU. A configuração retira os repositórios OCIR legados do gerenciamento Terraform via `removed { destroy = false }`.
- `infra/modules/oci/postgres/`: módulo do OCI Database with PostgreSQL, com padrão `PostgreSQL.VM.Standard.E5.Flex` na sub-rede privada `10.0.3.0/24`, credencial `VAULT_SECRET` e acesso ao banco restrito à sub-rede do OKE (`10.0.2.0/24`) em `TCP/5432`.
- `infra/environments/oci-data/` e `infra/environments/oci-k8s/`: separação simétrica da camada OCI em dois states independentes no bucket `solidarytech-tfstate-prod` (`oci-data/terraform.tfstate` com `module.network`, `module.postgres` e `oci_identity_policy.oke_service_policy`, exportando `vcn_id`, `lb_subnet_id`, `oke_subnet_id`, `db_subnet_id` e `postgres_private_ip`; `oci-k8s/terraform.tfstate` com `module.oke` recebendo os OCIDs de rede por variáveis explícitas e exportando `oke_cluster_id` e `oke_cluster_endpoint`). O diretório `infra/environments/oci-prod/` permanece apenas como legado documentado; consulte o [guia de migração de state OCI](./docs/oci-state-migration.md).
- Modo `destroy-finops` (padrão seguro para pausas entre demonstrações): remove apenas os recursos com cobrança recorrente (`aws-eks`, `oci-k8s`, instância EC2 da réplica PostgreSQL em `aws-data` e instância PostgreSQL E5 em `oci-data`), preservando a tabela DynamoDB `solidarytech-volunteers`, VPC/VCN, sub-redes, gateways, Security Lists/Groups, volume EBS GP3 de dados PostgreSQL, buckets de state remoto, OCI Vault e imagens no GHCR para retomada rápida no próximo `apply`. O modo `destroy-all` remove integralmente os 4 ambientes.
- `infra/modules/aws/dynamodb/`: módulo Terraform da tabela `solidarytech-volunteers` (`PAY_PER_REQUEST`, chave HASH `volunteer_id` String, PITR habilitado e criptografia gerenciada AWS), compatível com AWS Academy Learner Lab e com tags FinOps obrigatórias.
- `infra/modules/aws/postgres-replica/`: módulo Terraform para a rede multi-AZ e camada de dados relacional AWS (VPC `10.20.0.0/16` com sub-redes públicas e privadas em pelo menos 2 Availability Zones, Security Group restringindo `TCP/5432` exclusivamente aos CIDRs autorizados da OCI e às sub-redes internas/EKS, instância EC2 reutilizando `LabInstanceProfile`/`LabRole` sem criar roles IAM customizadas, volume dedicado EBS GP3 e bootstrap `user_data` com PostgreSQL 15 via SSL/TLS). Exporta `vpc_id`, `public_subnet_ids`, `private_subnet_ids` e `postgres_replica_private_ip` e inclui scripts auxiliares de subscription lógica unidirecional (`configure-subscription.sh`) e promoção controlada (`promote-replica.sh` com encerramento da subscription e `setval` de sequences para prevenir split-brain).
- `infra/environments/aws-data/`: composição independente da camada de dados AWS (`dynamodb` e `postgres_replica`, state `aws-data/terraform.tfstate`).
- `infra/modules/aws/eks/` e `infra/environments/aws-eks/`: módulo e ambiente independente para o cluster Amazon EKS (`1.31` ou `1.32`, endpoint público habilitado) e Managed Node Group econômico (`t3.small` ou `t3.medium`, `min=1`, `desired=2`, `max=2`, state `aws-eks/terraform.tfstate`). Recebe `vpc_id` e `subnet_ids` explicitamente (sem criar segunda VPC nem acoplar `terraform_remote_state`) e exige dois papéis IAM distintos pré-existentes (`cluster_role_arn` confiável por `eks.amazonaws.com` e `node_role_arn` confiável por `ec2.amazonaws.com`), rejeitando `cluster_role_arn == node_role_arn` via validação Terraform e sem criar recursos IAM. Destruir `aws-eks` não afeta `aws-data`.
- `.github/scripts/discover-aws-context.py`: script reutilizável de autodescoberta dinâmica para AWS e OCI executado após `prepare-aws-credentials.py`. Elimina a necessidade de cadastrar Repository Variables manuais (`AWS_LAB_ROLE_ARN`, `AWS_DATA_VPC_ID`, `AWS_DATA_SUBNET_IDS`, `AWS_POSTGRES_REPLICA_HOST`, `AWS_EKS_CLUSTER_ROLE_ARN`, `AWS_EKS_NODE_ROLE_ARN`, `OCI_AUTHORIZED_CIDRS`): resolve conta STS (mascarada em logs), `LabRole`/`LabInstanceProfile`, VPC e sub-redes multi-AZ tagged com `Project=SolidaryTech` e `Environment=Production`, prioriza `*-LabEksClusterRole-*`/`EKSClusterRole` e `*-LabEksNodeRole-*`/`EKSNodeRole` (sobre `LabRole` e `EMR_EC2_DefaultRole` para garantir permissões de pull no ECR dos add-ons do EKS), instância EC2 da réplica PostgreSQL 15, cluster EKS e IP público do NAT Gateway da OCI (com fallback seguro `["10.0.0.0/16"]`).
- `infra/scripts/oci-oke-gitops-bootstrap.sh`: bootstrap idempotente de ArgoCD, Traefik, Secrets do namespace e Application GitOps no OKE.
- Documentação de PCN, metas de RTO (30 min) e RPO (5 min), limitações reais da replicação lógica assíncrona e Forecast FinOps em [`docs/pcn-dr-runbook.md`](./docs/pcn-dr-runbook.md). Consulte também o [guia de capacidade e fallback OKE](./docs/oci_oke_argocd.md#7-capacidade-dos-worker-nodes-premissas-de-custo-e-papel-warm-standby).

## Estado do projeto

### Presente no repositório

- Código dos três microsserviços (`ngo-service`, `donation-service`, `volunteer-service`) com endpoints básicos de saúde e operação.
- Dockerfiles com suporte a `linux/arm64` e `linux/amd64` e arquivos de dependências.
- Scripts SQL iniciais para os bancos PostgreSQL dos serviços de ONGs e doações.
- Pipeline de CI e DevSecOps (`ci-apps.yml` e `_reusable-ci-devsecops.yml`) autenticado no GHCR via `GITHUB_TOKEN`, publicando imagens multi-arch (`linux/amd64` e `linux/arm64`) dos serviços com tag imutável `sha-<commit>` e digest SHA-256 (sem `latest` nem dependência do OCIR), além de executar detecção seletiva de alterações (`Scope Discovery`), linters, análise estática de segurança (gosec, Bandit, Trivy) e scan de imagens.
- Base Kustomize em `k8s/base/` e overlay `k8s/overlays/oci-prod/` com Namespace, Deployments com probes e `imagePullSecrets: ghcr-secret`, Services, Job de inicialização PostgreSQL, ConfigMap e Ingress Traefik, usando referências `ghcr.io/usercristian/sthackton-multicloud/*`.
- Application ArgoCD em `k8s/argocd/solidarytech-oci-prod.yaml` e bootstrap via Helm para ArgoCD e Traefik, com sincronização idempotente de `ghcr-secret`, `solidarytech-db-secret` e `solidarytech-aws-credentials` no namespace `solidarytech` durante cada execução.
- Job `update-gitops-manifests` no `ci-apps.yml` para atualizar apenas os serviços publicados com referências imutáveis GHCR (`sha-<commit>` e digest) e registrar a mudança por commit em `master` com `[skip ci]`; o CI de aplicações não acessa o cluster.
- Módulos Terraform simétricos AWS e OCI e 4 ambientes independentes (`infra/environments/aws-data`, `infra/environments/aws-eks`, `infra/environments/oci-data`, `infra/environments/oci-k8s`, validados localmente via `terraform validate`, sem `terraform apply` executado), overlay `k8s/overlays/aws-primary` com OpenTelemetry Collector para Datadog SaaS, catálogo consolidado de 4 workflows principais (`ci-apps.yml`, `infra-multicloud-lifecycle.yml` com modos `apply`/`destroy-finops`/`destroy-all`, `gitops-multicloud-bootstrap.yml`, `dr-failover-and-chaos.yml`) e 6 módulos `_reusable-*.yml`, guia de migração em `docs/oci-state-migration.md` e runbook PCN/DR/FinOps em `docs/pcn-dr-runbook.md`.
- Passo 1 de Observabilidade & SRE (ACP-002) configurado no repositório e validado localmente; a implantação/validação live no OKE não foi confirmada. O ambiente `oci-prod` configura um Node Pool ARM64 `VM.Standard.A1.Flex` por padrão, com 1 nó, 2 OCPUs, 12 GB de RAM e boot volume de 50 GB; o fallback pago pode ser tentado automaticamente após as opções Always Free quando `allow_paid_fallback=true` (padrão). A Application `k8s/argocd/solidarytech-observability-oci.yaml` gerencia `kube-prometheus-stack` `93.11.0`, Loki `7.7.0` em modo SingleBinary e Alloy `1.16.0`, com versões fixadas e sem PVCs. Prometheus e Loki usam `emptyDir` de 4 GiB e retenção de 2 dias e 48 horas, respectivamente; Grafana usa dados efêmeros limitados a 1 GiB e Alloy guarda posições em `emptyDir` de 512 MiB. O Alertmanager foi ativado na Etapa 3A com limites FinOps e armazenamento não persistente; as regras padrão do chart continuam desativadas. Traefik `43.0.0` expõe métricas na porta 9100, descobertas por `ServiceMonitor`; Grafana é publicado em `/grafana`. O dashboard `SolidaryTech - Observability Overview` cobre saúde e consumo do cluster/serviços, tráfego Traefik, métricas RED por serviço, SLOs do `donation-service` e logs OTLP do Loki. Consulte o [guia de arquitetura e uso da observabilidade](./docs/observability-architecture-and-usage.md).
- Passo 2 de Observabilidade & SRE (ACP-002) configurado no repositório e validado localmente (testes unitários Python e Go, renderização Kustomize); a validação live no OKE não foi executada. OpenTelemetry Collector `0.114.0` no namespace `observability` e instrumentação OTLP HTTP/Protobuf de traces, métricas e logs nos três microsserviços; `datadog/connector` gera métricas APM `trace.*` a partir dos traces e encaminha os traces ao exporter Datadog. Os logs de aplicação de `solidarytech` seguem para o Loki exclusivamente via OTLP. Consulte as seções 8 e 9 do [guia de observabilidade](./docs/observability-architecture-and-usage.md).
- Passo 3 de Observabilidade & SRE (Etapas 3A e 3B) implementado e validado localmente: recording rules RED/SLO, alertas HTTP 5xx e réplicas indisponíveis, Alertmanager enviando `repository_dispatch`, workflow de self-healing com allowlist, abertura/revogação temporária de TCP/6443, validação do rollout e endpoint `/health`, e PAT opcional sincronizado do OCI Vault. Nenhum workflow foi executado contra o OKE; a validação live não foi realizada. Consulte a seção 10 do [guia de observabilidade](./docs/observability-architecture-and-usage.md).
- Passo 4 de Observabilidade & SRE (ACP-002) implementado no repositório: o `datadog/connector` deriva métricas APM `trace.*` dos traces e o Collector exporta traces e métricas ao Datadog em paralelo a Prometheus/Loki; `DD_API_KEY` é recebido como GitHub Actions Secret e sincronizado ao Secret Kubernetes `datadog-secret`, com `DD_SITE` opcional. O runbook documenta validação de APM/Service Map/Watchdog e o ciclo ITSM com Jira Service Management e Slack. A implantação no OKE e as integrações nas contas externas não foram executadas nem validadas. Consulte o [guia de observabilidade](./docs/observability-architecture-and-usage.md) e o [runbook ITSM/AIOps](./docs/itsm-aiops-postmortem-runbook.md).
- Preflight automatizado de estado remoto (`infra/scripts/oci-state-preflight.sh`) com bucket `solidarytech-tfstate-prod` validado na OCI.
- Bootstrap idempotente e persistente do OCI Vault, Master Key, segredo de senha PostgreSQL e Auth Token OCIR (`infra/scripts/oci-secrets-preflight.sh`), executado pelo workflow de infraestrutura; o CI de aplicações apenas consome o token existente para publicar imagens.
- Módulos OCI de rede (`infra/modules/oci/network`) e Kubernetes/Registry (`infra/modules/oci/oke`), política IAM de serviço (`iam.tf`) e composição `infra/environments/oci-prod` validados via `terraform apply` e `terraform destroy` no GitHub Actions.
- Módulo PostgreSQL gerenciado (`infra/modules/oci/postgres`); conectividade privada entre OKE ARM64 (`10.0.2.0/24`) e PostgreSQL (`10.0.3.0/24:5432`) validada.
- Workflows consolidados de ciclo de vida multicloud (`infra-multicloud-lifecycle.yml`, `_reusable-terraform-oci.yml`, `_reusable-terraform-aws.yml`), bootstrap paralelo (`gitops-multicloud-bootstrap.yml`, `_reusable-k8s-bootstrap-oci.yml`, `_reusable-k8s-bootstrap-aws.yml`) e DR/SRE (`dr-failover-and-chaos.yml`, `_reusable-smoke-validation.yml`) com sumários de execução.
- Regras de governança de engenharia e de workflows GitHub Actions em [`AGENTS.md`](./AGENTS.md).

### Planejado ou pendente de validação externa

- Execução live dos workflows consolidados `infra-multicloud-lifecycle.yml`, `gitops-multicloud-bootstrap.yml` e `dr-failover-and-chaos.yml` contra AWS e OCI, e fila SQS/DLQ.
- Configuração e validação live das integrações Datadog, Jira Service Management e Slack, incluindo a associação automatizada de execuções de self-healing aos incidentes.
- Rotação contínua dos Secrets sem nova execução do bootstrap.
- Testes automatizados funcionais dos microsserviços.
- AIOps avançado e validação de Disaster Recovery.

