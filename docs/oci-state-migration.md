# Guia de Migração de State OCI (`oci-prod` -> `oci-data` e `oci-k8s`)

Este documento descreve como migrar recursos já provisionados no ambiente legado `infra/environments/oci-prod` (`oci-prod/terraform.tfstate`) para os dois ambientes separados e simétricos da arquitetura multicloud:

- `infra/environments/oci-data` (`oci-data/terraform.tfstate`): `module.network`, `module.postgres` e `oci_identity_policy.oke_service_policy`.
- `infra/environments/oci-k8s` (`oci-k8s/terraform.tfstate`): `module.oke`.

Caso o ambiente `oci-prod` já tenha sido destruído (`terraform state list` vazio), nenhuma migração é necessária: basta executar `.github/workflows/infra-multicloud-lifecycle.yml` com `action=apply`.

## 1. Pré-requisitos

1. Terraform `>= 1.12.0` e OCI CLI autenticada em um terminal local confiável.
2. Nenhuma execução concorrente do workflow `infra-multicloud-lifecycle.yml`.
3. Variáveis de ambiente locais configuradas (sem versionar chaves ou tokens):
   - `OCI_NAMESPACE`: obtido via `oci os ns get --query 'data' --raw-output`
   - `OCI_REGION=sa-saopaulo-1`
   - `TF_STATE_BUCKET=solidarytech-tfstate-prod`
   - Credenciais Terraform (`TF_VAR_tenancy_ocid`, `TF_VAR_user_ocid`, `TF_VAR_fingerprint`, `TF_VAR_private_key_path`, `TF_VAR_compartment_ocid`, `TF_VAR_db_secret_id`).

## 2. Backup obrigatório do state legado

```bash
cd infra/environments/oci-prod
terraform init -input=false \
  -backend-config="namespace=${OCI_NAMESPACE}" \
  -backend-config="bucket=${TF_STATE_BUCKET}" \
  -backend-config="key=oci-prod/terraform.tfstate" \
  -backend-config="region=${OCI_REGION}"

terraform state pull > /tmp/oci-prod-backup.tfstate
cp /tmp/oci-prod-backup.tfstate /tmp/oci-data-work.tfstate
cp /tmp/oci-prod-backup.tfstate /tmp/oci-k8s-work.tfstate
```

## 3. Extrair o state de `oci-data`

Remova apenas o `module.oke` da cópia de trabalho de `oci-data` (sem tocar nos recursos reais na nuvem) e envie o state filtrado para `oci-data/terraform.tfstate`:

```bash
terraform state rm -state=/tmp/oci-data-work.tfstate module.oke

cd ../oci-data
terraform init -input=false \
  -backend-config="namespace=${OCI_NAMESPACE}" \
  -backend-config="bucket=${TF_STATE_BUCKET}" \
  -backend-config="key=oci-data/terraform.tfstate" \
  -backend-config="region=${OCI_REGION}"

terraform state push /tmp/oci-data-work.tfstate
terraform plan -input=false
```

Confirme no `terraform plan` de `oci-data` que nenhum recurso será destruído ou recriado (apenas eventual ajuste de tag `Layer = "oci-data"` in-place). Em seguida, capture os outputs de rede:

```bash
export TF_VAR_vcn_id="$(terraform output -raw vcn_id)"
export TF_VAR_lb_subnet_id="$(terraform output -raw lb_subnet_id)"
export TF_VAR_oke_subnet_id="$(terraform output -raw oke_subnet_id)"
```

## 4. Extrair o state de `oci-k8s`

Remova `module.network`, `module.postgres` e `oci_identity_policy.oke_service_policy` da cópia de trabalho de `oci-k8s`, mantendo apenas `module.oke`, e envie para `oci-k8s/terraform.tfstate`:

```bash
cd ../oci-prod
terraform state rm -state=/tmp/oci-k8s-work.tfstate \
  module.network \
  module.postgres \
  oci_identity_policy.oke_service_policy

cd ../oci-k8s
terraform init -input=false \
  -backend-config="namespace=${OCI_NAMESPACE}" \
  -backend-config="bucket=${TF_STATE_BUCKET}" \
  -backend-config="key=oci-k8s/terraform.tfstate" \
  -backend-config="region=${OCI_REGION}"

terraform state push /tmp/oci-k8s-work.tfstate
terraform plan -input=false
```

Confirme no `terraform plan` de `oci-k8s` que o cluster OKE e o Node Pool não serão recriados.

## 5. Encerramento do state legado e limpeza local

Após validar `terraform plan` limpo em ambos os novos ambientes (`oci-data` e `oci-k8s`):

```bash
cd ../oci-prod
terraform state rm module.network module.postgres oci_identity_policy.oke_service_policy module.oke
rm -f /tmp/oci-prod-backup.tfstate /tmp/oci-data-work.tfstate /tmp/oci-k8s-work.tfstate
```

Nunca armazene arquivos `.tfstate` dentro do repositório Git.
