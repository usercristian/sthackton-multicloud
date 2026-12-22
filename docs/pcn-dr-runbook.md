# SolidaryTech — Plano de Continuidade de Negócios (PCN), Disaster Recovery, SRE e FinOps

Este documento consolida a estratégia multicloud e de continuidade operacional do SolidaryTech entre Amazon Web Services (`us-east-1`) e Oracle Cloud Infrastructure (`sa-saopaulo-1`), registrando metas de recuperação, restrições técnicas reais, runbooks de failover/failback e previsão realista de custos FinOps.

## 1. Arquitetura Dual-Cloud e Isolamento de Estados

A infraestrutura multicloud é dividida em 4 ambientes Terraform simétricos com states completamente independentes para impedir que operações de desligamento ou destruição dos clusters Kubernetes afetem a camada base de rede e dados persistentes:

- Camada de dados AWS (`infra/environments/aws-data`, state `aws-data/terraform.tfstate`): VPC compartilhada (`10.20.0.0/16`) com sub-redes públicas e privadas em pelo menos 2 Availability Zones, tabela DynamoDB `solidarytech-volunteers` (`id` string como chave primária, `PAY_PER_REQUEST`, PITR ativo) e instância EC2 com volume EBS GP3 dedicado rodando PostgreSQL 15 como réplica lógica via SSL/TLS. Exporta explicitamente `vpc_id`, `public_subnet_ids`, `private_subnet_ids` e `postgres_replica_private_ip`.
- Camada de computação AWS (`infra/environments/aws-eks`, state `aws-eks/terraform.tfstate`): cluster Amazon EKS (`1.31` ou `1.32`) e Managed Node Group econômico (`t3.small` ou `t3.medium`, `min=1`, `desired=2`, `max=2`), acoplado à VPC e às sub-redes por variáveis explícitas de entrada (`vpc_id`, `subnet_ids`), sem criar segunda VPC, sem `terraform_remote_state` acoplado e exigindo dois papéis IAM distintos pré-existentes (`cluster_role_arn` confiável por `eks.amazonaws.com` e `node_role_arn` confiável por `ec2.amazonaws.com`).
- Camada de rede e dados OCI (`infra/environments/oci-data`, state `oci-data/terraform.tfstate`): VCN (`10.0.0.0/16`), gateways, tabelas de roteamento, Security Lists, sub-redes (`public-lb`, `private-oke`, `private-db`), política IAM `oci_identity_policy.oke_service_policy` e OCI Database with PostgreSQL privado (`10.0.3.0/24:5432`). Exporta explicitamente `vcn_id`, `lb_subnet_id`, `oke_subnet_id`, `db_subnet_id` e `postgres_private_ip`.
- Camada de computação OCI (`infra/environments/oci-k8s`, state `oci-k8s/terraform.tfstate`): cluster OKE Warm Standby em `sa-saopaulo-1` e Node Pool acoplados explicitamente a `vcn_id`, `lb_subnet_id` e `oke_subnet_id`, exportando `oke_cluster_id` e `oke_cluster_endpoint`. Para migrar recursos existentes do legado `oci-prod/terraform.tfstate`, consulte [docs/oci-state-migration.md](./oci-state-migration.md).

```mermaid
flowchart TB
    subgraph GH["GitHub e Supply Chain"]
        GHCR["GHCR (ghcr.io)\nImagens multi-arch sha-commit + digest"]
        GHA["GitHub Actions\nPreflight / Lifecycle / Bootstrap / Failover"]
    end

    subgraph AWS["AWS Primary (us-east-1)"]
        subgraph VPC["VPC aws-data (10.20.0.0/16, >=2 AZs)"]
            EKS["EKS Primary (aws-eks)\nTraefik Classic LB + 3 servicos + OTel"]
            PG_AWS[("EC2 PostgreSQL 15 + EBS GP3\nReplica Logica SSL/TLS")]
        end
        DDB[("DynamoDB\nsolidarytech-volunteers (PITR)")]
    end

    subgraph OCI["OCI Warm Standby (sa-saopaulo-1)"]
        OKE["OKE Warm Standby\nTraefik + ArgoCD + 3 servicos + OTel"]
        PG_OCI[("OCI Managed PostgreSQL 15\nPrimario Logico Privado")]
    end

    DD["Datadog SaaS\nAPM, Tracing e Watchdog"]

    GHCR --> EKS
    GHCR --> OKE
    EKS -->|TCP/5432 SSL| PG_AWS
    EKS --> DDB
    OKE -->|TCP/5432| PG_OCI
    OKE --> DDB
    PG_OCI -.->|Replicacao Logica Assincrona SSL/TLS| PG_AWS
    EKS -->|OTLP| DD
    OKE -->|OTLP| DD
```

## 2. Objetivos de Continuidade (PCN — RTO e RPO)

| Serviço / Camada | RTO Alvo | RPO Alvo | Mecanismo Técnico | Limitações Reais Documentadas |
|---|---:|---:|---|---|
| `donation-service` (PostgreSQL `donations`) | 30 min | 5 min | Replicação lógica unidirecional PostgreSQL 15 (OCI -> AWS) sobre SSL/TLS + failover de computação via `dr-failover-and-chaos.yml` (`operation=failover`) | A replicação lógica é assíncrona; não garante RPO ~0 sem monitoramento contínuo de lag WAL (`pg_stat_subscription`). Promoção na AWS exige execução controlada de `solidarytech-pg-promote.sh --confirm-promote` para encerrar subscriptions e recalibrar `donations_id_seq` via `setval()`. |
| `ngo-service` (PostgreSQL `ngos`) | 30 min | 5 min | Mesmo canal de replicação lógica PostgreSQL 15 (`sub_oci_ngos`) | Mesma natureza assíncrona e exigência de sincronização de `ngos_id_seq` na promoção. O schema inicial na réplica é criado sem seeds para evitar conflito de `UNIQUE (email)` durante `copy_data = true`. |
| `volunteer-service` (AWS DynamoDB) | 30 min | Contrato gerenciado AWS (PITR por segundo) | Tabela `solidarytech-volunteers` (`PAY_PER_REQUEST`, PITR ativo) consumida pelos dois clusters | Segue o contrato gerenciado do DynamoDB AWS. Em caso de expiração da sessão do AWS Academy Learner Lab (credenciais temporárias STS), as chamadas ao DynamoDB falham até a renovação do bloco `AWS_CREDENTIALS` nos clusters; `/volunteers/health` permanece ativo, mas `GET /volunteers/{ngo_id}` depende da sessão AWS ativa. |
| Observabilidade Dual-Cloud | 30 min | N/A (telemetria) | OpenTelemetry Collector em `oci-prod` e Collector minimalista em `aws-primary` enviando traces e métricas OTLP para o Datadog SaaS (`deployment.environment=oci-prod` vs `aws-primary`) | Requer `DD_API_KEY` válida sincronizada em `datadog-secret` nos dois clusters. |

## 3. Restrições Reais do AWS Academy Learner Lab e Trade-offs

1. Credenciais temporárias unificadas: o Learner Lab emite credenciais STS com validade limitada (~4 horas). Todos os workflows AWS consomem o GitHub Secret unificado `AWS_CREDENTIALS` (formato INI) via `.github/scripts/prepare-aws-credentials.py`, mascarando os valores e removendo o arquivo temporário ao término da execução.
2. Proibição de criar roles e políticas IAM: nenhum módulo Terraform em `infra/modules/aws/` cria `aws_iam_role`, `aws_iam_policy` ou `aws_iam_instance_profile`.
   - `aws-data` reutiliza `LabRole` (`lab_role_arn`) e `LabInstanceProfile` (`lab_instance_profile_name`).
   - `aws-eks` exige duas roles distintas pré-existentes (`cluster_role_arn` confiável por `eks.amazonaws.com` e `node_role_arn` confiável por `ec2.amazonaws.com`), com validação Terraform bloqueando `cluster_role_arn == node_role_arn`. O script `.github/scripts/discover-aws-context.py` prioriza `*-LabEksClusterRole-*`/`EKSClusterRole` e `*-LabEksNodeRole-*`/`EKSNodeRole` (que já possuem `AmazonEC2ContainerRegistryReadOnly` para pull dos add-ons EKS no ECR) sobre `LabRole` e `EMR_EC2_DefaultRole`, e o preflight embutido em `infra-multicloud-lifecycle.yml` (`_reusable-terraform-aws.yml`) audita o `AssumeRolePolicyDocument` antes do `apply`.
3. Ingress Controller sem AWS Load Balancer Controller: o bootstrap EKS (`gitops-multicloud-bootstrap.yml` -> `_reusable-k8s-bootstrap-aws.yml`) instala Traefik `43.0.0` via Helm usando o padrão nativo `LoadBalancer` do chart (controlador in-tree da AWS / Classic Load Balancer). Essa decisão é consciente para não exigir criação de IAM OIDC/IRSA e políticas customizadas do AWS Load Balancer Controller no Learner Lab.
4. Sem NAT Gateway pago na VPC AWS: a VPC `aws-data` disponibiliza sub-redes públicas e privadas em 2 AZs; a EC2 da réplica e o EKS utilizam as sub-redes públicas com Security Groups restritivos (`TCP/5432` limitado exclusivamente aos CIDRs da OCI e da VPC interna) para evitar ~USD 32/mês fixos de NAT Gateway.

## 4. Runbook de Operação, Failover e Failback

### 4.1 Provisionamento e Bootstrap Multicloud (workflows consolidados, sem Repository Variables manuais)

Nenhuma Repository Variable manual precisa ser cadastrada para operar a infraestrutura AWS. O catálogo consolidado reúne 4 workflows principais (`ci-apps.yml`, `infra-multicloud-lifecycle.yml`, `gitops-multicloud-bootstrap.yml`, `dr-failover-and-chaos.yml`) e 6 módulos `_reusable-*.yml`:

1. Renove a sessão no AWS Academy Learner Lab e atualize o GitHub Secret `AWS_CREDENTIALS` com o bloco `[default]` completo.
2. Execute `.github/workflows/infra-multicloud-lifecycle.yml` com `action=apply`:
   - Estágio 1 (paralelo e independente): `AWS Data` (`aws-data` com preflight AWS Academy embutido e autodescoberta de `oci_authorized_cidrs`) e `OCI Data` (`oci-data` exportando `vcn_id`, `lb_subnet_id`, `oke_subnet_id`, `db_subnet_id`, `postgres_private_ip`).
   - Estágio 2 (independente por nuvem): `AWS EKS` (`aws-eks` após `aws-data`) e `OCI OKE` (`oci-k8s` após `oci-data`). Falha em uma nuvem não bloqueia a outra.
3. Execute `.github/workflows/gitops-multicloud-bootstrap.yml` (disparo direto, zero inputs): executa em paralelo o bootstrap de OCI OKE via `_reusable-k8s-bootstrap-oci.yml` (lendo `oke_cluster_id` de `oci-k8s` e `postgres_private_ip` de `oci-data`) e AWS EKS via `_reusable-k8s-bootstrap-aws.yml`, reutilizando a senha PostgreSQL existente (`POSTGRES_PASSWORD`, `AWS_POSTGRES_PASSWORD` ou `solidarytech-postgres-password` no OCI Vault).
   - O bootstrap AWS calcula no runner o verifier SCRAM-SHA-256 (4096 iterações) a partir da senha já resolvida, cifra-o com uma chave RSA efêmera criada na EC2 e envia somente o ciphertext no `send-command`. A chave privada e o verifier descriptografado ficam temporariamente em `/run` e são removidos ao concluir; há também uma remoção temporizada caso a execução do workflow seja interrompida. A senha e o verifier não são incluídos nos parâmetros SSM nem nos logs/summaries. Não é utilizado SSM Parameter Store, nem são necessárias permissões `ssm:PutParameter`, `ssm:GetParameter`, `ssm:DeleteParameter` ou `kms:Decrypt` para esse transporte. A execução aguarda a conclusão da sincronização da role e dos privilégios nos bancos, tabelas e sequences antes do deploy.
   - A tabela de voluntários usa `id` (`S`) como chave de partição e a API continua incluindo `volunteer_id` no item como identificador compatível. Uma tabela legada com `volunteer_id` como chave é rejeitada pelo bootstrap sem exclusão ou recriação automática; planeje migração e preservação dos dados antes de aplicar Terraform, pois a chave primária não pode ser alterada in-place.
4. Fora das janelas de demonstração, execute `.github/workflows/infra-multicloud-lifecycle.yml` com `action=destroy-finops` (padrão recomendado):
   - Remove `AWS EKS` e `OCI OKE` (incluindo Load Balancers) no estágio 1; no estágio 2 remove apenas a EC2 paga em `aws-data` (`-target=module.postgres_replica.aws_volume_attachment.pg_data -target=module.postgres_replica.aws_instance.pg_replica`) e a instância PostgreSQL E5 paga em `oci-data` (`-target=module.postgres`).
   - Preserva tabela DynamoDB `solidarytech-volunteers`, VPC/VCN, sub-redes, gateways, Security Lists/Groups, volume EBS GP3 de dados PostgreSQL, buckets de state, OCI Vault e imagens no GHCR — permitindo retomada rápida no próximo `action=apply`.
   - Use `action=destroy-all` apenas quando desejar desmontar integralmente os 4 ambientes (inclusive VPC/VCN, EBS GP3 e DynamoDB).

### 4.2 Promoção controlada da réplica PostgreSQL 15 na AWS (em falha da OCI)

Caso o PostgreSQL primário da OCI fique indisponível e a AWS assuma escrita definitiva:

1. Confirme que o primário OCI está isolado ou indisponível para impedir escrita concorrente (split-brain).
2. Conecte-se à EC2 da réplica via SSM Session Manager e execute:

```bash
sudo /usr/local/sbin/solidarytech-pg-promote.sh --confirm-promote
```

O script executa `ALTER SUBSCRIPTION ... DISABLE`, `SET (slot_name = NONE)`, `DROP SUBSCRIPTION`, remove `default_transaction_read_only` nos bancos `ngos` e `donations` e sincroniza todas as sequences (`ngos_id_seq`, `donations_id_seq`) via `setval()`.

### 4.3 Failover de contingência (AWS EKS -> OCI OKE Warm Standby)

Quando a sessão AWS Academy expirar ou o cluster EKS falhar:

1. Execute `.github/workflows/dr-failover-and-chaos.yml` selecionando `operation=failover` (e `aws_failure_mode=destroy-eks` ou `scale-zero`).
2. O workflow valida o estado `ACTIVE` do OKE Warm Standby, libera temporariamente `TCP/6443` apenas para o IPv4 do runner, escala/verifica `ngo-service`, `donation-service` e `volunteer-service`, revoga `TCP/6443` em `if: always()` e executa smoke tests em `/ngos`, `/donations` e `/volunteers/1` via `_reusable-smoke-validation.yml`.
3. Valide o relatório publicado no `$GITHUB_STEP_SUMMARY` e redirecione clientes/DNS para o endpoint Traefik da OCI.

### 4.4 Failback controlado (OCI -> AWS)

1. Renove a sessão no AWS Academy Learner Lab e atualize `AWS_CREDENTIALS`.
2. Execute `infra-multicloud-lifecycle.yml` com `action=apply` para rodar o preflight AWS Academy e restaurar `aws-data`/`aws-eks` conforme necessário.
3. Valide a integridade dos dados entre PostgreSQL OCI e AWS (resincronize e recrie subscriptions via `/usr/local/sbin/solidarytech-pg-configure-subscription.sh` se a réplica tiver sido promovida anteriormente, evitando split-brain).
4. Execute `gitops-multicloud-bootstrap.yml` (disparo direto, zero inputs) para sincronizar `aws-primary` e `oci-prod` em paralelo.
5. Valide `/ngos`, `/donations`, `/volunteers/1` e telemetria no Datadog (`deployment.environment=aws-primary`), retorne o tráfego para o endpoint EKS e execute `infra-multicloud-lifecycle.yml` com `action=destroy` fora da janela de demonstração.

## 5. Forecast FinOps Realista (AWS e OCI)

Valores estimados para referência na região `us-east-1` (AWS) e `sa-saopaulo-1` (OCI). Custos efetivos dependem de tabela vigente do provedor, tráfego de rede e validação real no AWS Cost Explorer e no OCI Cost Analysis. Nenhum recurso deve ser presumido como custo zero sem validação em faturamento.

| Provedor / Camada | Recurso | Premissa de Sizing | Custo Estimado / Hora (USD) | Custo Mensal Contínuo 730h (USD) | Custo em Janela Efêmera 20h/mês (USD) |
|---|---|---|---:|---:|---:|
| AWS (`aws-eks`) | Amazon EKS Control Plane | 1 cluster (`1.31`/`1.32`) | ~0,1000 | ~73,00 | ~2,00 |
| AWS (`aws-eks`) | EKS Worker Nodes (EC2) | 2 x `t3.medium` On-Demand | ~0,0832 | ~60,74 | ~1,66 |
| AWS (`aws-eks`) | EKS Worker Nodes (alternativa econômica) | 2 x `t3.small` On-Demand | ~0,0416 | ~30,37 | ~0,83 |
| AWS (`aws-eks`) | Classic Load Balancer (Traefik in-tree) | 1 CLB + tráfego baixo | ~0,0250 | ~18,25 | ~0,50 |
| AWS (`aws-data`) | EC2 Réplica PostgreSQL 15 | 1 x `t3.small` On-Demand | ~0,0208 | ~15,18 | ~0,42 (ou contínuo se mantido) |
| AWS (`aws-data`) | Volumes EBS GP3 (EC2) | 20 GB raiz + 30 GB dados (50 GB) | ~0,0055 | ~4,00 | ~4,00 (enquanto existir) |
| AWS (`aws-data`) | DynamoDB `solidarytech-volunteers` | `PAY_PER_REQUEST` + PITR (baixo volume) | variável | ~1,00 a 3,00 | ~1,00 |
| OCI (`oci-prod`) | OKE Basic Cluster + `VM.Standard.A1.Flex` | 1 nó, 2 OCPUs, 12 GB (sujeito à capacidade Always Free) | 0,00 se coberto pela cota Always Free | 0,00* (validar no Cost Analysis) | 0,00* |
| OCI (`oci-prod`) | Fallback OKE pago (`A2`/`E3`/`E4`/`Standard3`) | 1 nó, 2 OCPUs, 12 GB (se ativado) | ~0,06 a 0,10 | ~45,00 a 75,00 | ~1,20 a 2,00 |
| OCI (`oci-prod`) | OCI Managed PostgreSQL (`E5.Flex`) + NAT GW + LB | 1 OCPU / 16 GB + rede/LB | variável (serviços pagos) | ~80,00 a 140,00 | ~2,50 a 4,00 |

*Observação FinOps: o subtotal contínuo apenas do `aws-eks` (`Control Plane + 2x t3.medium + Classic LB`) ultrapassa USD 150/mês (~USD 73/mês só do Control Plane EKS), e o PostgreSQL gerenciado na OCI também incorre em custo contínuo. Por esse motivo, a separação simétrica em 4 states (`aws-data`, `aws-eks`, `oci-data`, `oci-k8s`) e o modo `destroy-finops` do `infra-multicloud-lifecycle.yml` encerram apenas recursos faturados por hora (EKS, OKE, Load Balancers, EC2 da réplica e PostgreSQL E5), preservando DynamoDB, VPC/VCN, volume EBS GP3, buckets de state, OCI Vault e imagens no GHCR para retomada rápida no próximo `apply`.

## 6. Estado da Validação

- Configurações Terraform (`aws-data`, `aws-eks`, `oci-data`, `oci-k8s`), overlays Kustomize (`aws-primary`, `oci-prod`), scripts shell/Python e catálogo consolidado de 4 workflows principais + 5 `_reusable-*.yml` validados localmente.
- Provisionamento live na AWS/OCI, migração de state legado (`docs/oci-state-migration.md`), execução de `infra-multicloud-lifecycle.yml` (`apply`/`destroy-finops`/`destroy-all`), `gitops-multicloud-bootstrap.yml` e `dr-failover-and-chaos.yml`, replicação lógica em tempo real e simulação live de failover/failback permanecem pendentes de execução controlada em nuvem.
