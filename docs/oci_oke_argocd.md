# SolidaryTech — Arquitetura OCI, OKE, GHCR & ArgoCD

Blueprint Visual da Plataforma Cloud-Native & GitOps na Oracle Cloud Infrastructure (`sa-saopaulo-1`)

[Topologia](#1-topologia-cloud--kubernetes) •
[Mapa de Componentes](#2-mapa-de-componentes) •
[Fluxo GitOps & GHCR](#3-fluxo-gitops--ghcr) •
[Cluster OKE & Workloads](#4-cluster-oke--workloads) •
[Ciclo de Vida ArgoCD](#5-ciclo-de-vida-argocd) •
[Matriz de Segurança](#6-matriz-de-segurança)

## 1. Topologia Cloud & Kubernetes

```mermaid
flowchart TB
    subgraph Internet["Camada Externa"]
        Client["Clientes / API Consumers"]
        Admin["Operador GitOps"]
        Git["GitHub (k8s/overlays/oci-prod)"]
        Actions["GitHub Actions (CI / Bootstrap)"]
        GHCR["GitHub Container Registry<br/>ghcr.io"]
    end

    subgraph OCI["OCI Region: sa-saopaulo-1"]
        Vault["OCI Vault<br/>solidarytech-vault-prod"]
        Bucket["Object Storage<br/>solidarytech-tfstate-prod"]

        subgraph VCN["VCN Isolada"]
            subgraph PubNet["Subnet Pública"]
                LB["OCI Load Balancer<br/>(Traefik Ingress)"]
            end

            subgraph PrivNet["Subnet Privada"]
                subgraph OKE["OKE Cluster - Warm Standby (A1 ARM64 sujeito a capacidade; fallback pago E4/E3/Standard3)"]
                    Traefik["Traefik Proxy<br/>ns: traefik"]
                    Argo["ArgoCD<br/>ns: argocd (/argocd)"]

                    subgraph AppNS["ns: solidarytech"]
                        NGO["ngo-service :8081"]
                        DON["donation-service :8082"]
                        VOL["volunteer-service :8083"]
                        JOB["db-init Job"]
                    end
                end

                PG[("OCI PostgreSQL Privado<br/>DBs: ngos | donations")]
            end
        end
    end

    Client -->|HTTP :80| LB
    Admin -->|HTTP :80 /argocd| LB
    LB --> Traefik

    Traefik -->|/ngos| NGO
    Traefik -->|/donations| DON
    Traefik -->|/volunteers| VOL
    Traefik -->|/argocd| Argo

    NGO & DON --> PG
    JOB -->|psql gexec| PG

    Actions -->|State| Bucket
    Actions -->|Secrets| Vault
    Actions -->|Push sha-commit + digest| GHCR
    Actions -->|Update Tag/Digest| Git

    Argo -->|Sync Manifests| Git
    Argo -->|Reconcile| AppNS
    OKE -->|Pull via ghcr-secret| GHCR
```

## 2. Mapa de Componentes

```mermaid
mindmap
  root((SolidaryTech OCI))
    OKE Cluster
      Control Plane Gerenciado (Warm Standby)
      Node Pool A1 Always Free sujeito a capacidade; A2/E4/E3/Standard3 pagos sob demanda
      Runtime CRI-O Enforcing
    GHCR Registry
      Endpoint ghcr.io
      Imagens linux/amd64 + linux/arm64
      Tags Imutaveis sha-commit e Digest
      Auth via ghcr-secret
    ArgoCD
      Application solidarytech-oci-prod
      Subpath /argocd via Traefik
      Kustomize LoadRestrictionsNone
      Senha bcrypt via OCI Vault
    Traefik Ingress
      OCI Public Load Balancer
      Roteamento PathPrefix
      Zero exposição direta de Pods
    Segurança & Vault
      solidarytech-vault-prod
      Regra 6443 efêmera no bootstrap
      PostgreSQL em subnet privada
```

| Domínio | Recurso | Identificador / Endpoint | Função |
| --- | --- | --- | --- |
| OKE | Cluster Kubernetes (Warm Standby) | `solidarytech-oke-cluster` | Nós `VM.Standard.A1.Flex` ARM64 por padrão (até 2 OCPUs / 12 GB Always Free, sujeito à disponibilidade); `A2.Flex` e x86 `E4/E3/Standard3.Flex` são sob demanda pagos |
| GHCR | Container Registry Neutro | `ghcr.io/<owner>/<repo>/*` | Armazenamento de imagens multi-arch (`linux/amd64`, `linux/arm64`) com tag imutável `sha-<commit>` e digest SHA-256 |
| ArgoCD | GitOps Controller | `solidarytech-oci-prod` (`/argocd`) | Reconciliação contínua entre `k8s/overlays/oci-prod` e o cluster |
| Ingress | Traefik + OCI LB | Subnet Pública (`:80`) | Ponto único de entrada HTTP para APIs e interface web do ArgoCD |
| Vault | Cofre de Segredos | `solidarytech-vault-prod` | Guarda credenciais PostgreSQL, senhas administrativas do ArgoCD/Grafana e tokens opcionais |
| Dados | PostgreSQL Privado | Subnet Privada (`:5432`) | Bancos `ngos` e `donations` isolados da internet (origem da replicação lógica para a camada AWS) |

## 3. Fluxo GitOps & GHCR

> [!NOTE]
> Desacoplamento CI - CD: O GitHub Actions nunca aplica manifestos de aplicação diretamente no OKE. Ele autentica no GHCR (`ghcr.io`) via `GITHUB_TOKEN`, publica imagens multi-arch com tag imutável `sha-<commit>` e digest, e atualiza o overlay no Git; o ArgoCD detecta o commit e executa o rollout.

```mermaid
sequenceDiagram
    autonumber
    participant Dev as Developer
    participant GH as GitHub (master)
    participant CI as ci-apps.yml
    participant GHCR as GHCR (ghcr.io)
    participant Argo as ArgoCD
    participant OKE as OKE Nodes (CRI-O)

    Dev->>GH: Push em services/**
    GH->>CI: Dispara build multi-arch
    CI->>GHCR: docker buildx push :sha-COMMIT (amd64 + arm64)
    CI->>GH: Commit [skip ci] em kustomization.yaml (newTag + digest)
    Argo->>GH: Polling / Detecção de nova referência imutável
    Argo->>OKE: Aplica Deployment atualizado
    OKE->>GHCR: Pull autenticado (ghcr-secret @ ghcr.io)
    GHCR-->>OKE: Imagem da arquitetura do worker selecionada
    OKE-->>Argo: RollingUpdate concluído (1/1 Ready)
```

## 4. Cluster OKE & Workloads

```mermaid
graph LR
    subgraph IngressLayer["Roteamento Traefik"]
        R1["/ngos/*"]
        R2["/donations/*"]
        R3["/volunteers/*"]
        R4["/argocd/*"]
    end

    subgraph Namespaces["Namespaces OKE"]
        subgraph NS1["ns: solidarytech"]
            S1["Service :8081"] --> D1["Deployment: ngo-service"]
            S2["Service :8082"] --> D2["Deployment: donation-service"]
            S3["Service :8083"] --> D3["Deployment: volunteer-service"]
            J1["Job: db-init (docker.io/library/postgres:15-alpine)"]
            SA["ServiceAccount: default + ghcr-secret"]
        end

        subgraph NS2["ns: argocd"]
            S4["Service: argocd-server :80"] --> D4["ArgoCD Server & Repo Server"]
        end
    end

    R1 --> S1
    R2 --> S2
    R3 --> S3
    R4 --> S4
    SA -.-> D1 & D2 & D3
```

## 5. Ciclo de Vida ArgoCD

```mermaid
stateDiagram-v2
    [*] --> Bootstrap: gitops-oke-bootstrap.yml
    Bootstrap --> SecretSync: Lê Vault & injeta bcrypt em argocd-secret
    SecretSync --> AppCreated: Aplica k8s/argocd/solidarytech-oci-prod.yaml
    AppCreated --> Syncing: Kustomize renderiza overlay oci-prod
    Syncing --> Healthy: Pods 1/1 Running & Jobs Completed
    Healthy --> OutOfSync: Novo commit SHA no Git
    OutOfSync --> Syncing: Auto-Sync & Self-Heal
```

| Parâmetro ArgoCD | Valor Configurado | Onde é Definido |
| --- | --- | --- |
| **Application** | `solidarytech-oci-prod` | `k8s/argocd/solidarytech-oci-prod.yaml` |
| **Source Path** | `k8s/overlays/oci-prod` | `k8s/argocd/solidarytech-oci-prod.yaml` |
| **Root Path Web** | `/argocd` (`configs.params."server.rootpath"`) | `infra/scripts/oci-oke-gitops-bootstrap.sh` |
| **Kustomize Options** | `--load-restrictor LoadRestrictionsNone` | `infra/scripts/oci-oke-gitops-bootstrap.sh` |
| **Admin Password** | Hash `bcrypt` do segredo `solidarytech-argocd-admin-password` | `infra/scripts/oci-oke-gitops-bootstrap.sh` |

## 6. Matriz de Segurança

> [!IMPORTANT]
> **Zero-Trust na API Kubernetes:** A porta `TCP/6443` permanece bloqueada na Security List `solidarytech-sl-public-lb`. Durante o bootstrap ou destroy, o GitHub Actions libera apenas o IPv4 efêmero do runner (`temp-gh-runner-<run_id>-<attempt>`), limpa regras órfãs e revoga o acesso em `if: always()`.

| Camada | Controle Implementado | Evidência no Repositório |
| --- | --- | --- |
| Segredos | Zero credenciais no Git ou logs; leitura dinâmica do OCI Vault e GitHub Secrets | `infra/scripts/oci-secrets-preflight.sh` |
| Rede API | Liberação temporária e autorrevogável de `TCP/6443` por IP do runner | `.github/workflows/gitops-oke-bootstrap.yml` |
| Banco de Dados | PostgreSQL isolado em subnet privada sem IP público | `infra/modules/oci/` |
| Supply Chain | Imagens multi-arch no GHCR referenciadas por `sha-<commit>` e digest imutável (sem `latest`) | `k8s/overlays/oci-prod/kustomization.yaml` |
| Hardening Pods | `allowPrivilegeEscalation: false` e `capabilities.drop: ["ALL"]` no `db-init` | `k8s/overlays/oci-prod/db-init-job.yaml` |
| FinOps & Estado | Tags padronizadas (`Project=SolidaryTech`, `Environment=Production`, `CostCenter=NGO-Core`) e recursos persistentes fora do `terraform destroy` | `infra/environments/oci-prod/` |

### Credenciais AWS Academy

Para executar o preflight AWS ou sincronizar a tabela DynamoDB durante o bootstrap GitOps, crie o único GitHub Actions repository secret de autenticação AWS, chamado `AWS_CREDENTIALS`, e cole diretamente o bloco de credenciais do AWS Academy Learner Lab:

```ini
[default]
aws_access_key_id=<AWS_ACCESS_KEY_ID>
aws_secret_access_key=<AWS_SECRET_ACCESS_KEY>
aws_session_token=<AWS_SESSION_TOKEN>
```

O parser aceita `[default]` ou, se ausente, a primeira seção do INI; exige `aws_access_key_id` e `aws_secret_access_key` e lê `aws_session_token` quando presente. O conteúdo é gravado em `${RUNNER_TEMP}/aws-credentials` com permissão `600`; o arquivo é removido por uma etapa `if: always()`. Os valores são mascarados antes de serem exportados para as etapas seguintes. `AWS_CREDENTIALS` é o único secret GitHub necessário para autenticação AWS; os secrets individuais não são usados. O INI nunca é escrito no `$GITHUB_STEP_SUMMARY` nem incluído no Secret Kubernetes: `solidarytech-aws-credentials` recebe somente as variáveis de ambiente necessárias ao serviço.

As credenciais do Learner Lab são temporárias: atualize `AWS_CREDENTIALS` com o bloco recém-baixado após iniciar uma nova sessão e antes de executar o [`aws-academy-preflight.yml`](../.github/workflows/aws-academy-preflight.yml) ou o [`gitops-oke-bootstrap.yml`](../.github/workflows/gitops-oke-bootstrap.yml). Não cole credenciais em manifests, tickets, logs ou sumários.

## 7. Capacidade dos Worker Nodes, Premissas de Custo e Papel Warm Standby

O Node Pool usa `VM.Standard.A1.Flex`, 2 OCPUs e 12 GB de RAM como perfil padrão Always Free (dentro do limite Always Free de até 2 OCPUs / 12 GB adotado pelo projeto na região `sa-saopaulo-1`), com imagem OKE `aarch64`. Esse shape está sujeito à disponibilidade de capacidade física da OCI, que pode retornar `Out of host capacity` ou `LimitExceeded` ao criar o pool, mesmo quando a configuração Terraform é válida.

Na arquitetura multicloud e de Disaster Recovery, o OKE exerce o papel de ambiente de computação Warm Standby / sob demanda. Não se deve assumir custo zero sem validação efetiva no OCI Cost Analysis: embora o shape `VM.Standard.A1.Flex` (dentro das cotas Always Free) e o control plane `BASIC_CLUSTER` se enquadrem na camada gratuita, recursos associados como `VM.Standard.A2.Flex` (shape ARM64 pago, não Always Free), fallbacks x86 (`E4.Flex`, `E3.Flex`, `Standard3.Flex`), OCI Database with PostgreSQL (`PostgreSQL.VM.Standard.E5.Flex`), NAT Gateway, Load Balancer e volumes podem gerar cobrança conforme uso e região.

No `workflow_dispatch` de `infra-oci-lifecycle.yml`, `action=apply` executa `terraform apply -auto-approve -input=false` nesta ordem de custo:

| Ordem | Shape | OCPUs | Memória | Classe |
|---:|---|---:|---:|---|
| 1 | `VM.Standard.A1.Flex` | 2 | 12 GB | Always Free |
| 2 | `VM.Standard.A1.Flex` | 1 | 8 GB | Always Free |
| 3 | `VM.Standard.E4.Flex` | 2 | 12 GB | Sob demanda |
| 4 | `VM.Standard.E3.Flex` | 2 | 12 GB | Sob demanda |
| 5 | `VM.Standard3.Flex` | 2 | 12 GB | Sob demanda |

Para cada candidato, o próprio `terraform apply` calcula e aplica o plano usando `worker_shape`, `worker_ocpus` e `worker_memory_gb`; não há um `terraform plan` congelado antes da fila. Somente um erro `Out of host capacity` ou `LimitExceeded` associado ao recurso `node_pool` permite avançar. Antes da tentativa seguinte, o workflow tenta marcar o Node Pool como tainted para que ele seja recriado, sem marcar VCN, subnets, Control Plane, Vault ou OCIR. Erros de autenticação, rede, validação ou qualquer outro tipo interrompem o job imediatamente. Se toda a fila aplicável falhar, o resumo do job lista cada candidato e a mensagem de capacidade/cota retornada.

`allow_paid_fallback` é booleano e tem padrão `true`. Assim, uma execução manual `apply` pode prosseguir automaticamente para E4, E3 e Standard3 depois das duas tentativas A1, gerando custos conforme região, consumo e duração. Defina `allow_paid_fallback=false` para limitar a fila às duas opções Always Free; se ambas falharem, o workflow termina sem tentar os shapes pagos. A opção legada `enable_x86_fallback` continua aceita como compatibilidade para permitir os candidatos pagos.

O módulo seleciona imagem Oracle Linux 8 pelo shape e arquitetura: `aarch64` para A1/A2, e não-`aarch64` nem `GPU` para E3/E4/Standard3. A tag `CapacityMode` é `always-free-arm64` para A1 e `ondemand-fallback` para os demais. O resumo do workflow registra shape, sizing, imagem e aviso FinOps quando um candidato pago vence.

Depois da demonstração, para retornar ao Always Free, execute `action=apply` com `allow_paid_fallback=false`; o workflow tentará somente A1 2/12 e A1 1/8 e falhará sem ampliar para shapes pagos se não houver capacidade. Para remover o ambiente, execute `action=destroy` no mesmo workflow. A substituição do Node Pool pode interromper os workloads durante a transição. O bootstrap aceita workers `arm64` e `amd64`, os manifests de observabilidade não restringem essas arquiteturas e as imagens dos microsserviços são publicadas para ambas.