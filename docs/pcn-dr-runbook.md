# SolidaryTech — Plano de Continuidade de Negócios (PCN), Disaster Recovery, SRE e FinOps

Este documento consolida a estratégia multicloud e de continuidade operacional do SolidaryTech entre Amazon Web Services (`us-east-1`) e Oracle Cloud Infrastructure (`sa-saopaulo-1`), registrando metas de recuperação, restrições técnicas reais, runbooks de failover/failback e previsão realista de custos FinOps.

## 1. Arquitetura Dual-Cloud e Isolamento de Estados

A infraestrutura AWS é dividida em dois ambientes Terraform com states S3 completamente independentes para impedir que operações de desligamento ou destruição do cluster Kubernetes afetem dados persistentes:

- Camada de dados (`infra/environments/aws-data`, state `aws-data/terraform.tfstate`): VPC compartilhada (`10.20.0.0/16`) com sub-redes públicas e privadas em pelo menos 2 Availability Zones, tabela DynamoDB `solidarytech-volunteers` (`PAY_PER_REQUEST`, PITR ativo) e instância EC2 com volume EBS GP3 dedicado rodando PostgreSQL 15 como réplica lógica via SSL/TLS. Exporta explicitamente `vpc_id`, `public_subnet_ids`, `private_subnet_ids` e `postgres_replica_private_ip`.
- Camada de computação (`infra/environments/aws-eks`, state `aws-eks/terraform.tfstate`): cluster Amazon EKS (`1.31` ou `1.32`) e Managed Node Group econômico (`t3.small` ou `t3.medium`, `min=1`, `desired=2`, `max=2`), acoplado à VPC e às sub-redes por variáveis explícitas de entrada (`vpc_id`, `subnet_ids`), sem criar segunda VPC, sem `terraform_remote_state` acoplado e exigindo dois papéis IAM distintos pré-existentes (`cluster_role_arn` confiável por `eks.amazonaws.com` e `node_role_arn` confiável por `ec2.amazonaws.com`).
- Contingência OCI (`infra/environments/oci-prod`, state `oci-prod/terraform.tfstate`): cluster OKE Warm Standby em `sa-saopaulo-1` e OCI Database with PostgreSQL privado (`10.0.3.0/24:5432`).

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
| `donation-service` (PostgreSQL `donations`) | 30 min | 5 min | Replicação lógica unidirecional PostgreSQL 15 (OCI -> AWS) sobre SSL/TLS + failover de computação via `failover-eks-to-oke.yml` | A replicação lógica é assíncrona; não garante RPO ~0 sem monitoramento contínuo de lag WAL (`pg_stat_subscription`). Promoção na AWS exige execução controlada de `solidarytech-pg-promote.sh --confirm-promote` para encerrar subscriptions e recalibrar `donations_id_seq` via `setval()`. |
| `ngo-service` (PostgreSQL `ngos`) | 30 min | 5 min | Mesmo canal de replicação lógica PostgreSQL 15 (`sub_oci_ngos`) | Mesma natureza assíncrona e exigência de sincronização de `ngos_id_seq` na promoção. O schema inicial na réplica é criado sem seeds para evitar conflito de `UNIQUE (email)` durante `copy_data = true`. |
| `volunteer-service` (AWS DynamoDB) | 30 min | Contrato gerenciado AWS (PITR por segundo) | Tabela `solidarytech-volunteers` (`PAY_PER_REQUEST`, PITR ativo) consumida pelos dois clusters | Segue o contrato gerenciado do DynamoDB AWS. Em caso de expiração da sessão do AWS Academy Learner Lab (credenciais temporárias STS), as chamadas ao DynamoDB falham até a renovação do bloco `AWS_CREDENTIALS` nos clusters; `/volunteers/health` permanece ativo, mas `GET /volunteers/{ngo_id}` depende da sessão AWS ativa. |
| Observabilidade Dual-Cloud | 30 min | N/A (telemetria) | OpenTelemetry Collector em `oci-prod` e Collector minimalista em `aws-primary` enviando traces e métricas OTLP para o Datadog SaaS (`deployment.environment=oci-prod` vs `aws-primary`) | Requer `DD_API_KEY` válida sincronizada em `datadog-secret` nos dois clusters. |

## 3. Restrições Reais do AWS Academy Learner Lab e Trade-offs

1. Credenciais temporárias unificadas: o Learner Lab emite credenciais STS com validade limitada (~4 horas). Todos os workflows AWS consomem o GitHub Secret unificado `AWS_CREDENTIALS` (formato INI) via `.github/scripts/prepare-aws-credentials.py`, mascarando os valores e removendo o arquivo temporário ao término da execução.
2. Proibição de criar roles e políticas IAM: nenhum módulo Terraform em `infra/modules/aws/` cria `aws_iam_role`, `aws_iam_policy` ou `aws_iam_instance_profile`.
   - `aws-data` reutiliza `LabRole` (`lab_role_arn`) e `LabInstanceProfile` (`lab_instance_profile_name`).
   - `aws-eks` exige duas roles distintas pré-existentes (`cluster_role_arn` confiável por `eks.amazonaws.com` e `node_role_arn` confiável por `ec2.amazonaws.com`), com validação Terraform bloqueando `cluster_role_arn == node_role_arn`. O workflow `.github/workflows/aws-academy-preflight.yml` inspeciona os `AssumeRolePolicyDocument` da conta antes de qualquer `apply`.
3. Ingress Controller sem AWS Load Balancer Controller: o bootstrap EKS (`.github/workflows/gitops-eks-bootstrap.yml`) instala Traefik via Helm usando `service.type=LoadBalancer` do controlador in-tree da AWS (Classic Load Balancer). Essa decisão é consciente para não exigir criação de IAM OIDC/IRSA e políticas customizadas do AWS Load Balancer Controller no Learner Lab.
4. Sem NAT Gateway pago na VPC AWS: a VPC `aws-data` disponibiliza sub-redes públicas e privadas em 2 AZs; a EC2 da réplica e o EKS utilizam as sub-redes públicas com Security Groups restritivos (`TCP/5432` limitado exclusivamente aos CIDRs da OCI e da VPC interna) para evitar ~USD 32/mês fixos de NAT Gateway.

## 4. Runbook de Operação, Failover e Failback

### 4.1 Pré-verificação e provisionamento AWS (sem Repository Variables manuais)

Nenhuma Repository Variable manual precisa ser cadastrada para operar a infraestrutura AWS. O script `.github/scripts/discover-aws-context.py` descobre automaticamente conta STS, `LabRole`, `LabInstanceProfile`, VPC, sub-redes multi-AZ, papéis IAM distintos para EKS, instância EC2 da réplica PostgreSQL 15, cluster EKS e IP público do NAT Gateway da OCI (com fallback seguro `10.0.0.0/16` quando a OCI estiver inativa):

1. Renove a sessão no AWS Academy Learner Lab e atualize o GitHub Secret `AWS_CREDENTIALS` com o bloco `[default]` completo.
2. Execute `.github/workflows/aws-academy-preflight.yml` (disparo direto, sem formulário) e verifique no Summary:
   - Validade STS e presença de `LabRole` / `LabInstanceProfile`.
   - Diagnóstico `AssumeRolePolicyDocument` confirmando disponibilidade de dois papéis distintos (`eks.amazonaws.com` e `ec2.amazonaws.com`).
   - Sondagens `--dry-run` e `describe-*` para VPC, Security Group, EBS GP3, EC2, DynamoDB e EKS.
3. Execute `.github/workflows/infra-aws-lifecycle.yml` com `target=aws-data`, `action=plan` e depois `action=apply`. O workflow resolve automaticamente `TF_VAR_lab_role_arn`, `TF_VAR_lab_instance_profile_name`, o bucket S3 determinístico de state e `TF_VAR_oci_authorized_cidrs` (via NAT Gateway da OCI quando ativo ou fallback `["10.0.0.0/16"]`).
4. Execute `.github/workflows/infra-aws-lifecycle.yml` com `target=aws-eks`, `action=plan` e depois `action=apply`. O workflow descobre automaticamente `TF_VAR_vpc_id`, `TF_VAR_subnet_ids`, `TF_VAR_cluster_role_arn` e `TF_VAR_node_role_arn` (falhando com diagnóstico claro antes do Terraform caso o Learner Lab não possua dois papéis distintos).
5. Execute `.github/workflows/gitops-eks-bootstrap.yml` (disparo direto). O workflow descobre automaticamente o cluster EKS e o IP privado da EC2 réplica PostgreSQL 15, reutiliza a senha PostgreSQL já existente no repositório (`POSTGRES_PASSWORD`, `AWS_POSTGRES_PASSWORD` ou `solidarytech-postgres-password` no OCI Vault), instala Traefik (Classic LB in-tree), cria os Secrets (`ghcr-secret`, `solidarytech-db-secret`, `solidarytech-aws-credentials`, `datadog-secret`) e aplica `k8s/overlays/aws-primary`.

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

1. Execute `.github/workflows/failover-eks-to-oke.yml` informando `confirm_failover=yes`, `target_replicas=1` (ou `2`) e o motivo auditável.
2. O workflow valida o estado `ACTIVE` do OKE Warm Standby, libera temporariamente `TCP/6443` apenas para o IPv4 do runner, escala/verifica `ngo-service`, `donation-service` e `volunteer-service`, executa smoke tests em `/ngos`, `/donations` e `/volunteers/1` pelo Traefik da OCI e revoga `TCP/6443` em `if: always()`.
3. Valide o relatório publicado no `$GITHUB_STEP_SUMMARY` e redirecione clientes/DNS para o endpoint Traefik da OCI.

### 4.4 Failback controlado (OCI -> AWS)

1. Renove a sessão no AWS Academy Learner Lab e atualize `AWS_CREDENTIALS`.
2. Execute `aws-academy-preflight.yml` para confirmar credenciais e permissões.
3. Valide a integridade dos dados entre PostgreSQL OCI e AWS (resincronize e recrie subscriptions via `/usr/local/sbin/solidarytech-pg-configure-subscription.sh` se a réplica tiver sido promovida anteriormente, evitando split-brain).
4. Reprovisione `aws-eks` (se destruído por FinOps) via `infra-aws-lifecycle.yml` (`target=aws-eks`, `action=apply`) e execute `gitops-eks-bootstrap.yml`.
5. Valide `/ngos`, `/donations`, `/volunteers/1` e telemetria no Datadog (`deployment.environment=aws-primary`), retorne o tráfego para o endpoint EKS e reduza/desative recursos sob demanda na OCI.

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

*Observação FinOps: o subtotal contínuo apenas do `aws-eks` (`Control Plane + 2x t3.medium + Classic LB`) ultrapassa USD 150/mês (~USD 73/mês só do Control Plane EKS), consumindo rapidamente créditos acadêmicos do AWS Academy. Por esse motivo, a separação de states entre `aws-data` e `aws-eks` é obrigatória: fora das janelas de demonstração, deve-se executar `infra-aws-lifecycle.yml` com `target=aws-eks`, `action=destroy` e `confirm_destroy=yes`, reduzindo o custo recorrente em mais de 85% sem perder a tabela DynamoDB nem os dados da réplica PostgreSQL em `aws-data`.

## 6. Estado da Validação

- Configurações Terraform (`aws-data`, `aws-eks`, `oci-prod`), overlays Kustomize (`aws-primary`, `oci-prod`), scripts shell e workflows GitHub Actions validados localmente.
- Provisionamento live na AWS/OCI, execução de `aws-academy-preflight.yml`, bootstrap live no EKS, replicação lógica em tempo real e simulação live de failover/failback permanecem pendentes de execução controlada em nuvem.
