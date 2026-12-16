#!/usr/bin/env bash
set -euo pipefail
set +x

: "${OCI_CLI_COMPARTMENT:?Variável OCI_CLI_COMPARTMENT não definida}"
: "${OCI_CLI_USER:?Variável OCI_CLI_USER não definida}"
: "${OCI_CLI_REGION:=sa-saopaulo-1}"
: "${OKE_CLUSTER_ID:?Variável OKE_CLUSTER_ID não definida}"
: "${POSTGRES_PRIVATE_IP:?Variável POSTGRES_PRIVATE_IP não definida}"
: "${POSTGRES_ADMIN_USERNAME:?Variável POSTGRES_ADMIN_USERNAME não definida}"

SCRIPT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
REPO_ROOT=$(cd -- "${SCRIPT_DIR}/../.." && pwd)
SECRET_HELPER="${REPO_ROOT}/.github/scripts/k8s-secret-helper.py"

VAULT_NAME="solidarytech-vault-prod"
GHCR_VAULT_SECRET_NAME="solidarytech-ghcr-token"
DB_SECRET_NAME="solidarytech-postgres-password"
ARGOCD_ADMIN_PASSWORD_SECRET_NAME="solidarytech-argocd-admin-password"
GRAFANA_ADMIN_PASSWORD_SECRET_NAME="solidarytech-grafana-admin-password"
GITHUB_SELF_HEALING_TOKEN_SECRET_NAME="solidarytech-github-self-healing-token"
GHCR_USERNAME="${GHCR_USERNAME:-usercristian}"
POSTGRES_USER="${POSTGRES_ADMIN_USERNAME}"
POSTGRES_PORT="5432"

ARGOCD_SECRET_PATCH_FILE=""
DB_SECRET_JSON_FILE=""
PROBE_POD=""

mask_secret() {
  local value="$1"
  if [[ -n "${GITHUB_ACTIONS:-}" && -n "${value}" ]]; then
    printf '::add-mask::%s\n' "${value}"
  fi
}

cleanup() {
  unset GHCR_TOKEN GHCR_FALLBACK_TOKEN GHCR_PULL_TOKEN DB_PASSWORD
  unset ARGOCD_ADMIN_PASSWORD ARGOCD_ADMIN_PASSWORD_HASH GRAFANA_ADMIN_PASSWORD
  unset GITHUB_SELF_HEALING_TOKEN
  unset DD_API_KEY DD_SITE
  unset EXISTING_ADMIN_PASSWORD_HASH EXISTING_ADMIN_PASSWORD_HASH_BASE64
  unset ARGOCD_SECRET_JSON
  if [[ -n "${ARGOCD_SECRET_PATCH_FILE:-}" ]]; then
    rm -f -- "${ARGOCD_SECRET_PATCH_FILE}"
  fi
  if [[ -n "${DB_SECRET_JSON_FILE:-}" ]]; then
    rm -f -- "${DB_SECRET_JSON_FILE}"
  fi
  if [[ -n "${PROBE_POD:-}" ]]; then
    kubectl -n solidarytech delete pod "${PROBE_POD}" --ignore-not-found >/dev/null 2>&1 || true
  fi
}
trap cleanup EXIT

for command in oci jq base64 python3 helm kubectl; do
  if ! command -v "${command}" >/dev/null 2>&1; then
    echo "ERRO: Dependência obrigatória não encontrada: ${command}" >&2
    exit 1
  fi
done

if [[ ! -f "${SECRET_HELPER}" ]]; then
  echo "ERRO: Helper obrigatório não encontrado: ${SECRET_HELPER}" >&2
  exit 1
fi

python3 "${SECRET_HELPER}" validate-private-ip "${POSTGRES_PRIVATE_IP}"

echo "Validando cluster OKE pelo ID informado..."
CLUSTER=$(oci --auth api_key --region "${OCI_CLI_REGION}" ce cluster get \
  --cluster-id "${OKE_CLUSTER_ID}" \
  --query 'data')
[[ -n "${CLUSTER}" ]] || CLUSTER='{}'
CLUSTER_STATE=$(jq -r '."lifecycle-state" // empty' <<<"${CLUSTER}")
CLUSTER_COMPARTMENT=$(jq -r '."compartment-id" // empty' <<<"${CLUSTER}")
if [[ "${CLUSTER_STATE}" != "ACTIVE" ]]; then
  echo "ERRO: Cluster OKE não está ACTIVE (estado: ${CLUSTER_STATE:-desconhecido})." >&2
  exit 1
fi
if [[ "${CLUSTER_COMPARTMENT}" != "${OCI_CLI_COMPARTMENT}" ]]; then
  echo "ERRO: O cluster OKE pertence a um compartment diferente do configurado." >&2
  exit 1
fi

echo "Cluster OKE ativo e validado; carregando o Vault..."
VAULTS=$(oci --auth api_key --region "${OCI_CLI_REGION}" kms management vault list \
  --compartment-id "${OCI_CLI_COMPARTMENT}" \
  --all \
  --query 'data' || true)
VAULTS="${VAULTS:-[]}"
MATCHING_VAULTS=$(jq -c --arg name "${VAULT_NAME}" \
  '[.[] | select(."display-name" == $name)]' <<<"${VAULTS}")
VAULT_COUNT=$(jq 'length' <<<"${MATCHING_VAULTS}")
if [[ "${VAULT_COUNT}" -ne 1 ]]; then
  echo "ERRO: Esperado exatamente um Vault '${VAULT_NAME}'; encontrados: ${VAULT_COUNT}." >&2
  exit 1
fi

VAULT_ID=$(jq -r '.[0].id' <<<"${MATCHING_VAULTS}")
VAULT=$(oci --auth api_key --region "${OCI_CLI_REGION}" kms management vault get \
  --vault-id "${VAULT_ID}" \
  --query 'data')
[[ -n "${VAULT}" ]] || VAULT='{}'
VAULT_STATE=$(jq -r '."lifecycle-state" // empty' <<<"${VAULT}")
if [[ "${VAULT_STATE}" != "ACTIVE" ]]; then
  echo "ERRO: Vault '${VAULT_NAME}' não está ACTIVE (estado: ${VAULT_STATE:-desconhecido})." >&2
  exit 1
fi

get_secret_value() {
  local secret_name="$1"
  local encoded_content

  encoded_content=$(oci --auth api_key --region "${OCI_CLI_REGION}" \
    secrets secret-bundle get-secret-bundle-by-name \
    --vault-id "${VAULT_ID}" \
    --secret-name "${secret_name}" \
    --stage CURRENT \
    --query 'data."secret-bundle-content".content' \
    --raw-output)
  if [[ -z "${encoded_content}" || "${encoded_content}" == "null" ]]; then
    echo "ERRO: Conteúdo do secret '${secret_name}' não foi retornado." >&2
    return 1
  fi
  printf '%s' "${encoded_content}" | base64 --decode
}

DB_PASSWORD=$(get_secret_value "${DB_SECRET_NAME}")
if [[ -z "${DB_PASSWORD}" ]]; then
  echo "ERRO: Senha PostgreSQL retornada pelo Vault está vazia." >&2
  exit 1
fi
mask_secret "${DB_PASSWORD}"

GHCR_PULL_TOKEN="${GHCR_TOKEN:-}"
if [[ -z "${GHCR_PULL_TOKEN}" ]]; then
  GHCR_VAULT_SECRETS=$(oci --auth api_key --region "${OCI_CLI_REGION}" vault secret list \
    --compartment-id "${OCI_CLI_COMPARTMENT}" \
    --vault-id "${VAULT_ID}" \
    --name "${GHCR_VAULT_SECRET_NAME}" \
    --all \
    --query 'data' || true)
  GHCR_VAULT_SECRETS="${GHCR_VAULT_SECRETS:-[]}"
  MATCHING_GHCR_VAULT_SECRETS=$(jq -c --arg name "${GHCR_VAULT_SECRET_NAME}" \
    '[.[] | select(."secret-name" == $name and ."lifecycle-state" == "ACTIVE")]' \
    <<<"${GHCR_VAULT_SECRETS}")
  GHCR_VAULT_COUNT=$(jq 'length' <<<"${MATCHING_GHCR_VAULT_SECRETS}")
  if [[ "${GHCR_VAULT_COUNT}" -gt 1 ]]; then
    echo "ERRO: Mais de um secret '${GHCR_VAULT_SECRET_NAME}' ACTIVE encontrado no Vault." >&2
    exit 1
  elif [[ "${GHCR_VAULT_COUNT}" -eq 1 ]]; then
    GHCR_PULL_TOKEN=$(get_secret_value "${GHCR_VAULT_SECRET_NAME}")
    mask_secret "${GHCR_PULL_TOKEN}"
    echo "Token GHCR carregado do OCI Vault (${GHCR_VAULT_SECRET_NAME})."
  elif [[ -n "${GHCR_FALLBACK_TOKEN:-}" ]]; then
    GHCR_PULL_TOKEN="${GHCR_FALLBACK_TOKEN}"
    echo "Aviso: GHCR_READ_TOKEN e '${GHCR_VAULT_SECRET_NAME}' ausentes; usando GITHUB_TOKEN efêmero para ghcr-secret (para pacotes GHCR privados persistentes, configure GHCR_READ_TOKEN ou o segredo no Vault)."
  else
    echo "ERRO: Nenhum token disponível para criar ghcr-secret (configure GHCR_READ_TOKEN, '${GHCR_VAULT_SECRET_NAME}' no Vault ou GITHUB_TOKEN)." >&2
    exit 1
  fi
fi

DB_HOST="${POSTGRES_PRIVATE_IP}"

mkdir -p "${HOME}/.kube"
chmod 700 "${HOME}/.kube"
oci --auth api_key --region "${OCI_CLI_REGION}" ce cluster create-kubeconfig \
  --cluster-id "${OKE_CLUSTER_ID}" \
  --file "${HOME}/.kube/config" \
  --overwrite \
  --token-version 2.0.0 \
  --kube-endpoint PUBLIC_ENDPOINT
chmod 600 "${HOME}/.kube/config"

API_READY=0
for attempt in {1..36}; do
  if kubectl get --raw='/readyz' >/dev/null 2>&1; then
    API_READY=1
    break
  fi
  echo "API Kubernetes ainda não está pronta (tentativa ${attempt}/36); aguardando 5s."
  sleep 5
done
if [[ "${API_READY}" -ne 1 ]]; then
  echo "ERRO: API Kubernetes não ficou pronta após 180 segundos." >&2
  exit 1
fi

kubectl wait --for=condition=Ready nodes --all --timeout=180s
NODES=$(kubectl get nodes -o json)
NODE_COUNT=$(jq '.items | length' <<<"${NODES}")
NON_SUPPORTED_ARCH_COUNT=$(jq '[.items[] | select(
  .status.nodeInfo.architecture != "arm64" and
  .status.nodeInfo.architecture != "amd64"
)] | length' \
  <<<"${NODES}")
NODE_ARCHITECTURES=$(jq -r '[.items[].status.nodeInfo.architecture] | unique | join(", ")' \
  <<<"${NODES}")
if [[ "${NODE_COUNT}" -eq 0 || "${NON_SUPPORTED_ARCH_COUNT}" -ne 0 ]]; then
  echo "ERRO: Esperados nós Ready arm64 ou amd64; encontrados ${NODE_COUNT} nós, ${NON_SUPPORTED_ARCH_COUNT} com arquitetura não suportada (${NODE_ARCHITECTURES})." >&2
  exit 1
fi

echo "Instalando ou atualizando Traefik e ArgoCD..."
helm repo add traefik https://traefik.github.io/charts --force-update
helm repo add argo https://argoproj.github.io/argo-helm --force-update
helm repo add prometheus-community https://prometheus-community.github.io/helm-charts --force-update
helm repo update

helm upgrade --install traefik traefik/traefik \
  --version 43.0.0 \
  --namespace traefik \
  --create-namespace \
  --set deployment.replicas=1 \
  --set resources.requests.cpu=100m \
  --set resources.requests.memory=128Mi \
  --set metrics.prometheus.entryPoint=metrics \
  --set metrics.prometheus.addEntryPointsLabels=true \
  --set ports.metrics.enabled=true \
  --set ports.metrics.port=9100 \
  --set metrics.prometheus.service.enabled=true \
  --set metrics.prometheus.serviceMonitor.enabled=false \
  --wait \
  --timeout 10m

helm upgrade --install argocd argo/argo-cd \
  --namespace argocd \
  --create-namespace \
  --set 'configs.params.server\.insecure=true' \
  --set-string 'configs.params.server\.rootpath=/argocd' \
  --set-string 'configs.cm.kustomize\.buildOptions=--load-restrictor LoadRestrictionsNone' \
  --set dex.enabled=false \
  --set notifications.enabled=false \
  --set applicationSet.enabled=false \
  --set controller.resources.requests.cpu=100m \
  --set controller.resources.memory=256Mi \
  --set controller.resources.limits.cpu=250m \
  --set controller.resources.limits.memory=512Mi \
  --set repoServer.resources.requests.cpu=100m \
  --set repoServer.resources.memory=256Mi \
  --set repoServer.resources.limits.cpu=250m \
  --set repoServer.resources.limits.memory=512Mi \
  --set server.resources.requests.cpu=50m \
  --set server.resources.memory=128Mi \
  --set server.resources.limits.cpu=150m \
  --set server.resources.limits.memory=256Mi \
  --set redis.resources.requests.cpu=25m \
  --set redis.resources.memory=64Mi \
  --set redis.resources.limits.cpu=100m \
  --set redis.resources.limits.memory=128Mi \
  --wait \
  --timeout 10m

# =====================================================================
# ESTÁGIO 3: Namespace, Secrets com URL-encoding seguro e probe ativo
# =====================================================================
kubectl create namespace solidarytech --dry-run=client -o yaml | kubectl apply -f - >/dev/null
GHCR_PULL_TOKEN="${GHCR_PULL_TOKEN}" python3 "${SECRET_HELPER}" render-docker-secret \
  --namespace solidarytech \
  --name ghcr-secret \
  --server ghcr.io \
  --username "${GHCR_USERNAME}" \
  --password-env GHCR_PULL_TOKEN | kubectl apply -f - >/dev/null
kubectl -n solidarytech patch serviceaccount default \
  -p '{"imagePullSecrets":[{"name":"ghcr-secret"}]}' \
  >/dev/null
kubectl -n solidarytech delete secret ocir-secret --ignore-not-found >/dev/null

DB_PASSWORD="${DB_PASSWORD}" python3 "${SECRET_HELPER}" render-db-secret \
  --namespace solidarytech \
  --name solidarytech-db-secret \
  --host "${DB_HOST}" \
  --port "${POSTGRES_PORT}" \
  --user "${POSTGRES_USER}" \
  --password-env DB_PASSWORD | kubectl apply -f - >/dev/null

unset GHCR_TOKEN GHCR_FALLBACK_TOKEN GHCR_PULL_TOKEN DB_PASSWORD

umask 077
DB_SECRET_JSON_FILE=$(mktemp "${RUNNER_TEMP:-${TMPDIR:-/tmp}}/oke-db-secret.XXXXXX")
kubectl -n solidarytech get secret solidarytech-db-secret -o json > "${DB_SECRET_JSON_FILE}"
chmod 600 "${DB_SECRET_JSON_FILE}"
python3 "${SECRET_HELPER}" validate-db-secret \
  --input-file "${DB_SECRET_JSON_FILE}" \
  --expected-host "${DB_HOST}" \
  --expected-port "${POSTGRES_PORT}" \
  --expected-user "${POSTGRES_USER}"
rm -f -- "${DB_SECRET_JSON_FILE}"
DB_SECRET_JSON_FILE=""

if [[ -n "${AWS_ACCESS_KEY_ID:-}" && -n "${AWS_SECRET_ACCESS_KEY:-}" ]]; then
  python3 "${SECRET_HELPER}" render-opaque-secret \
    --namespace solidarytech \
    --name solidarytech-aws-credentials \
    --from-env AWS_ACCESS_KEY_ID=AWS_ACCESS_KEY_ID \
    --from-env AWS_SECRET_ACCESS_KEY=AWS_SECRET_ACCESS_KEY \
    --from-optional-env AWS_SESSION_TOKEN=AWS_SESSION_TOKEN | kubectl apply -f - >/dev/null
  if ! kubectl -n solidarytech get secret solidarytech-aws-credentials -o json \
    | jq -e '(.data.AWS_ACCESS_KEY_ID | length > 0) and
        (.data.AWS_SECRET_ACCESS_KEY | length > 0) and
        (.data.AWS_SESSION_TOKEN != null)' >/dev/null; then
    echo "ERRO: O Secret solidarytech-aws-credentials está incompleto no namespace solidarytech." >&2
    exit 1
  fi
  echo "Secret solidarytech-aws-credentials sincronizado antes do sync ArgoCD."
fi

PROBE_POD="pg-probe-oke-${GITHUB_RUN_ID:-local}-${RANDOM}"
python3 - "${PROBE_POD}" <<'PYTHON' | kubectl apply -f - >/dev/null
import json
import sys

print(json.dumps({
    "apiVersion": "v1",
    "kind": "Pod",
    "metadata": {"name": sys.argv[1], "namespace": "solidarytech"},
    "spec": {
        "restartPolicy": "Never",
        "containers": [{
            "name": "postgres-probe",
            "image": "docker.io/library/postgres:15-alpine",
            "command": ["sh", "-c", "sleep 3600"],
            "envFrom": [{"secretRef": {"name": "solidarytech-db-secret"}}],
            "resources": {
                "requests": {"cpu": "10m", "memory": "32Mi"},
                "limits": {"cpu": "100m", "memory": "64Mi"},
            },
        }],
    },
}))
PYTHON

if ! kubectl -n solidarytech wait --for=condition=Ready "pod/${PROBE_POD}" --timeout=90s >/dev/null 2>&1; then
  echo "ERRO: Pod de validação PostgreSQL no OKE não ficou Ready no prazo (90s)." >&2
  exit 1
fi
if ! kubectl -n solidarytech exec "${PROBE_POD}" -- sh -ceu \
  'nc -zv -w 3 "$POSTGRES_HOST" "$POSTGRES_PORT"' >/dev/null 2>&1; then
  echo "ERRO: Falha de conectividade TCP/${POSTGRES_PORT} do OKE até o PostgreSQL privado ${DB_HOST}." >&2
  exit 1
fi
if ! kubectl -n solidarytech exec "${PROBE_POD}" -- sh -ceu \
  'PGSSLMODE=require pg_isready -h "$POSTGRES_HOST" -p "$POSTGRES_PORT" -t 3' >/dev/null 2>&1; then
  echo "ERRO: Handshake SSL/TLS PostgreSQL (pg_isready) falhou no OKE contra ${DB_HOST}:${POSTGRES_PORT}." >&2
  exit 1
fi
if ! kubectl -n solidarytech exec "${PROBE_POD}" -- sh -ceu \
  '[ "$(PGPASSWORD="$POSTGRES_PASSWORD" PGSSLMODE=require PGCONNECT_TIMEOUT=10 psql -h "$POSTGRES_HOST" -p "$POSTGRES_PORT" -U "$POSTGRES_USER" -d postgres -v ON_ERROR_STOP=1 -Atqc "SELECT 1")" = "1" ]' \
  >/dev/null 2>&1; then
  echo "ERRO: Autenticação PostgreSQL via TLS falhou no OKE contra ${DB_HOST}:${POSTGRES_PORT}." >&2
  exit 1
fi
kubectl -n solidarytech delete pod "${PROBE_POD}" --ignore-not-found >/dev/null 2>&1
PROBE_POD=""
echo "Conectividade TCP/${POSTGRES_PORT}, SSL/TLS e autenticação PostgreSQL confirmadas no OKE."

kubectl rollout status deployment/argocd-server --namespace argocd --timeout=10m
kubectl rollout status deployment/argocd-repo-server --namespace argocd --timeout=10m
kubectl rollout status statefulset/argocd-application-controller --namespace argocd --timeout=10m
kubectl rollout status deployment/argocd-redis --namespace argocd --timeout=10m

ARGOCD_ADMIN_PASSWORD=$(get_secret_value "${ARGOCD_ADMIN_PASSWORD_SECRET_NAME}")
if [[ -z "${ARGOCD_ADMIN_PASSWORD}" ]]; then
  echo "ERRO: A senha administrativa do ArgoCD retornada pelo Vault está vazia." >&2
  exit 1
fi
mask_secret "${ARGOCD_ADMIN_PASSWORD}"

if ! python3 -c 'import bcrypt' >/dev/null 2>&1; then
  python3 -m pip install --quiet --disable-pip-version-check bcrypt
fi

ARGOCD_SECRET_JSON=$(kubectl -n argocd get secret argocd-secret -o json)
EXISTING_ADMIN_PASSWORD_HASH_BASE64=$(jq -r '.data["admin.password"] // empty' \
  <<<"${ARGOCD_SECRET_JSON}")
EXISTING_ADMIN_PASSWORD_HASH=""
if [[ -n "${EXISTING_ADMIN_PASSWORD_HASH_BASE64}" ]]; then
  EXISTING_ADMIN_PASSWORD_HASH=$(printf '%s' "${EXISTING_ADMIN_PASSWORD_HASH_BASE64}" \
    | base64 --decode)
fi
EXISTING_ADMIN_PASSWORD_MTIME=$(jq -r '.data["admin.passwordMtime"] // empty' \
  <<<"${ARGOCD_SECRET_JSON}")

PASSWORD_HASH_MATCH="false"
if [[ -n "${EXISTING_ADMIN_PASSWORD_HASH}" ]]; then
  PASSWORD_HASH_MATCH=$( \
    ARGOCD_ADMIN_PASSWORD="${ARGOCD_ADMIN_PASSWORD}" \
    EXISTING_ADMIN_PASSWORD_HASH="${EXISTING_ADMIN_PASSWORD_HASH}" \
    python3 - <<'PY'
import os
import bcrypt

try:
    matches = bcrypt.checkpw(
        os.environ["ARGOCD_ADMIN_PASSWORD"].encode(),
        os.environ["EXISTING_ADMIN_PASSWORD_HASH"].encode(),
    )
except (TypeError, ValueError):
    matches = False
print("true" if matches else "false")
PY
  )
fi

if [[ "${PASSWORD_HASH_MATCH}" != "true" || -z "${EXISTING_ADMIN_PASSWORD_MTIME}" ]]; then
  if [[ "${PASSWORD_HASH_MATCH}" == "true" ]]; then
    ARGOCD_ADMIN_PASSWORD_HASH="${EXISTING_ADMIN_PASSWORD_HASH}"
  else
    ARGOCD_ADMIN_PASSWORD_HASH=$( \
      ARGOCD_ADMIN_PASSWORD="${ARGOCD_ADMIN_PASSWORD}" \
      python3 -c 'import bcrypt, os; print(bcrypt.hashpw(os.environ["ARGOCD_ADMIN_PASSWORD"].encode(), bcrypt.gensalt()).decode("ascii"))'
    )
  fi
  if [[ -z "${ARGOCD_ADMIN_PASSWORD_HASH}" ]]; then
    echo "ERRO: Não foi possível gerar/verificar o hash administrativo do ArgoCD." >&2
    exit 1
  fi

  ARGOCD_SECRET_PATCH_FILE=$(mktemp "${TMPDIR:-/tmp}/argocd-secret-patch.XXXXXX")
  chmod 600 "${ARGOCD_SECRET_PATCH_FILE}"
  ARGOCD_ADMIN_PASSWORD_HASH="${ARGOCD_ADMIN_PASSWORD_HASH}" \
    ADMIN_PASSWORD_MTIME="$(date -u +%FT%TZ)" \
    python3 - "${ARGOCD_SECRET_PATCH_FILE}" <<'PY'
import json
import os
import sys
from pathlib import Path

patch = {
    "stringData": {
        "admin.password": os.environ["ARGOCD_ADMIN_PASSWORD_HASH"],
        "admin.passwordMtime": os.environ["ADMIN_PASSWORD_MTIME"],
    }
}
Path(sys.argv[1]).write_text(json.dumps(patch))
PY
  kubectl -n argocd patch secret argocd-secret \
    --type=merge \
    --patch-file "${ARGOCD_SECRET_PATCH_FILE}" \
    >/dev/null
else
  echo "Senha administrativa do ArgoCD já sincronizada; hash preservado."
fi

kubectl -n argocd delete secret argocd-initial-admin-secret \
  --ignore-not-found \
  >/dev/null
unset ARGOCD_ADMIN_PASSWORD ARGOCD_ADMIN_PASSWORD_HASH
unset EXISTING_ADMIN_PASSWORD_HASH EXISTING_ADMIN_PASSWORD_HASH_BASE64
unset ARGOCD_SECRET_JSON

kubectl create namespace observability --dry-run=client -o yaml | kubectl apply -f - >/dev/null
DD_SITE="${DD_SITE:-datadoghq.com}"
if [[ -n "${DD_API_KEY:-}" ]]; then
  DD_API_KEY="${DD_API_KEY}" python3 "${SECRET_HELPER}" render-opaque-secret \
    --namespace observability \
    --name datadog-secret \
    --from-env api-key=DD_API_KEY \
    --from-literal "site=${DD_SITE}" | kubectl apply -f - >/dev/null
  echo "Secret Datadog sincronizado no namespace observability."
else
  echo "Aviso: DD_API_KEY ausente; Secret datadog-secret não foi alterado."
fi
unset DD_API_KEY DD_SITE

GRAFANA_ADMIN_PASSWORD=$(get_secret_value "${GRAFANA_ADMIN_PASSWORD_SECRET_NAME}")
if [[ -z "${GRAFANA_ADMIN_PASSWORD}" ]]; then
  echo "ERRO: A senha administrativa do Grafana retornada pelo Vault está vazia." >&2
  exit 1
fi
mask_secret "${GRAFANA_ADMIN_PASSWORD}"

GRAFANA_ADMIN_PASSWORD="${GRAFANA_ADMIN_PASSWORD}" python3 "${SECRET_HELPER}" render-opaque-secret \
  --namespace observability \
  --name grafana-admin-secret \
  --from-literal admin-user=admin \
  --from-env admin-password=GRAFANA_ADMIN_PASSWORD | kubectl apply -f - >/dev/null
unset GRAFANA_ADMIN_PASSWORD

GITHUB_SELF_HEALING_SECRETS=$(oci --auth api_key --region "${OCI_CLI_REGION}" vault secret list \
  --compartment-id "${OCI_CLI_COMPARTMENT}" \
  --vault-id "${VAULT_ID}" \
  --name "${GITHUB_SELF_HEALING_TOKEN_SECRET_NAME}" \
  --all \
  --query 'data' || true)
GITHUB_SELF_HEALING_SECRETS="${GITHUB_SELF_HEALING_SECRETS:-[]}"
MATCHING_GITHUB_SELF_HEALING_SECRETS=$(jq -c --arg name "${GITHUB_SELF_HEALING_TOKEN_SECRET_NAME}" \
  '[.[] | select(."secret-name" == $name)]' <<<"${GITHUB_SELF_HEALING_SECRETS}")
GITHUB_SELF_HEALING_SECRET_COUNT=$(jq 'length' <<<"${MATCHING_GITHUB_SELF_HEALING_SECRETS}")
GITHUB_SELF_HEALING_TOKEN=""

if [[ "${GITHUB_SELF_HEALING_SECRET_COUNT}" -gt 1 ]]; then
  echo "ERRO: Mais de um secret '${GITHUB_SELF_HEALING_TOKEN_SECRET_NAME}' foi encontrado no Vault." >&2
  exit 1
elif [[ "${GITHUB_SELF_HEALING_SECRET_COUNT}" -eq 1 ]]; then
  GITHUB_SELF_HEALING_SECRET_ID=$(jq -r '.[0].id' <<<"${MATCHING_GITHUB_SELF_HEALING_SECRETS}")
  GITHUB_SELF_HEALING_SECRET_JSON=$(oci --auth api_key --region "${OCI_CLI_REGION}" vault secret get \
    --secret-id "${GITHUB_SELF_HEALING_SECRET_ID}" \
    --query 'data')
  [[ -n "${GITHUB_SELF_HEALING_SECRET_JSON}" ]] || GITHUB_SELF_HEALING_SECRET_JSON='{}'
  GITHUB_SELF_HEALING_SECRET_STATE=$(jq -r '."lifecycle-state" // empty' <<<"${GITHUB_SELF_HEALING_SECRET_JSON}")
  if [[ "${GITHUB_SELF_HEALING_SECRET_STATE}" != "ACTIVE" ]]; then
    echo "ERRO: Secret '${GITHUB_SELF_HEALING_TOKEN_SECRET_NAME}' não está ACTIVE (estado: ${GITHUB_SELF_HEALING_SECRET_STATE:-desconhecido})." >&2
    exit 1
  fi
  GITHUB_SELF_HEALING_TOKEN=$(get_secret_value "${GITHUB_SELF_HEALING_TOKEN_SECRET_NAME}")
  if [[ -z "${GITHUB_SELF_HEALING_TOKEN}" ]]; then
    echo "ERRO: O secret '${GITHUB_SELF_HEALING_TOKEN_SECRET_NAME}' está vazio." >&2
    exit 1
  fi
  mask_secret "${GITHUB_SELF_HEALING_TOKEN}"
else
  echo "Secret opcional '${GITHUB_SELF_HEALING_TOKEN_SECRET_NAME}' ausente; nenhum token será enviado ao Kubernetes."
fi

EXISTING_GITHUB_SELF_HEALING_SECRET=$(kubectl -n observability get secret alertmanager-github-secret \
  --ignore-not-found \
  -o json)
if [[ -n "${GITHUB_SELF_HEALING_TOKEN}" || -z "${EXISTING_GITHUB_SELF_HEALING_SECRET}" ]]; then
  if [[ -z "${GITHUB_SELF_HEALING_TOKEN}" ]]; then
    echo "Criando Secret placeholder sem token; GitHub dispatch ficará indisponível até cadastrar o PAT e repetir o bootstrap."
  fi
  GITHUB_SELF_HEALING_TOKEN="${GITHUB_SELF_HEALING_TOKEN}" python3 "${SECRET_HELPER}" render-opaque-secret \
    --namespace observability \
    --name alertmanager-github-secret \
    --from-optional-env github-token=GITHUB_SELF_HEALING_TOKEN | kubectl apply -f - >/dev/null
elif [[ -z "${GITHUB_SELF_HEALING_TOKEN}" ]]; then
  echo "Secret Kubernetes existente preservado; o segredo opcional não está no OCI Vault."
fi
unset GITHUB_SELF_HEALING_TOKEN

echo "Instalando ou atualizando os CRDs do Prometheus Operator..."
PROMETHEUS_OPERATOR_CRDS=(
  alertmanagerconfigs.monitoring.coreos.com
  alertmanagers.monitoring.coreos.com
  podmonitors.monitoring.coreos.com
  probes.monitoring.coreos.com
  prometheusagents.monitoring.coreos.com
  prometheuses.monitoring.coreos.com
  prometheusrules.monitoring.coreos.com
  scrapeconfigs.monitoring.coreos.com
  servicemonitors.monitoring.coreos.com
  thanosrulers.monitoring.coreos.com
)

# Adota apenas CRDs v0.95.2 sem proprietário de outro release Helm ou Application ArgoCD.
for crd in "${PROMETHEUS_OPERATOR_CRDS[@]}"; do
  if ! CRD_JSON=$(kubectl get crd "${crd}" --ignore-not-found -o json); then
    echo "ERRO: Não foi possível consultar o CRD '${crd}' para validar sua propriedade." >&2
    exit 1
  fi
  if [[ -z "${CRD_JSON}" || "${CRD_JSON}" == "null" ]]; then
    continue
  fi

  CRD_OWNERSHIP=$(jq -r '[
    .metadata.labels["app.kubernetes.io/managed-by"] // "",
    .metadata.annotations["meta.helm.sh/release-name"] // "",
    .metadata.annotations["meta.helm.sh/release-namespace"] // "",
    .metadata.annotations["operator.prometheus.io/version"] // "",
    .metadata.annotations["argocd.argoproj.io/tracking-id"] // "",
    .metadata.labels["app.kubernetes.io/instance"] // "",
    .metadata.labels["argocd.argoproj.io/instance"] // ""
  ] | join("|")' <<<"${CRD_JSON}")
  IFS='|' read -r CRD_MANAGED_BY CRD_HELM_RELEASE CRD_HELM_NAMESPACE \
    CRD_OPERATOR_VERSION CRD_ARGO_TRACKING_ID CRD_APP_INSTANCE CRD_ARGO_INSTANCE \
    <<<"${CRD_OWNERSHIP}"

  if [[ -n "${CRD_MANAGED_BY}" && "${CRD_MANAGED_BY}" != "Helm" ]]; then
    echo "ERRO: CRD '${crd}' pertence a '${CRD_MANAGED_BY}', não será transferido ao Helm." >&2
    exit 1
  fi
  if [[ -n "${CRD_HELM_RELEASE}" && "${CRD_HELM_RELEASE}" != "prometheus-operator-crds" ]] ||
    [[ -n "${CRD_HELM_NAMESPACE}" && "${CRD_HELM_NAMESPACE}" != "observability" ]]; then
    echo "ERRO: CRD '${crd}' contém metadados de outro release Helm; não será transferido." >&2
    exit 1
  fi
  if [[ "${CRD_OPERATOR_VERSION}" != "0.95.2" ]]; then
    echo "ERRO: CRD '${crd}' não declara a versão esperada do Operator (0.95.2); não será transferido." >&2
    exit 1
  fi
  if [[ -n "${CRD_ARGO_TRACKING_ID}" &&
    "${CRD_ARGO_TRACKING_ID}" != "solidarytech-observability-oci:"* ]]; then
    echo "ERRO: CRD '${crd}' está associado a outra Application ArgoCD; não será transferido." >&2
    exit 1
  fi
  if [[ -n "${CRD_APP_INSTANCE}" &&
    "${CRD_APP_INSTANCE}" != "solidarytech-observability-oci" &&
    "${CRD_APP_INSTANCE}" != "kube-prometheus-stack" ]]; then
    echo "ERRO: CRD '${crd}' está associado a outra instância; não será transferido." >&2
    exit 1
  fi
  if [[ -n "${CRD_ARGO_INSTANCE}" &&
    "${CRD_ARGO_INSTANCE}" != "solidarytech-observability-oci" ]]; then
    echo "ERRO: CRD '${crd}' está associado a outra Application ArgoCD; não será transferido." >&2
    exit 1
  fi

  echo "Transferindo a propriedade do CRD existente '${crd}' para o release Helm..."
  kubectl label crd "${crd}" app.kubernetes.io/managed-by=Helm --overwrite >/dev/null
  kubectl annotate crd "${crd}" \
    meta.helm.sh/release-name=prometheus-operator-crds \
    meta.helm.sh/release-namespace=observability \
    --overwrite >/dev/null
  if [[ -n "${CRD_APP_INSTANCE}" ]]; then
    kubectl label crd "${crd}" app.kubernetes.io/instance- >/dev/null
  fi
  if [[ -n "${CRD_ARGO_INSTANCE}" ]]; then
    kubectl label crd "${crd}" argocd.argoproj.io/instance- >/dev/null
  fi
  if [[ -n "${CRD_ARGO_TRACKING_ID}" ]]; then
    kubectl annotate crd "${crd}" argocd.argoproj.io/tracking-id- >/dev/null
  fi
done

helm upgrade --install prometheus-operator-crds prometheus-community/prometheus-operator-crds \
  --version 33.0.2 \
  --namespace observability \
  --wait \
  --timeout 10m

kubectl apply -f - >/dev/null <<'YAML'
apiVersion: networking.k8s.io/v1
kind: Ingress
metadata:
  name: argocd-server
  namespace: argocd
spec:
  ingressClassName: traefik
  rules:
    - http:
        paths:
          - path: /argocd
            pathType: Prefix
            backend:
              service:
                name: argocd-server
                port:
                  number: 80
YAML

# =====================================================================
# ESTÁGIO 4 (Parte A): Aplicar Applications ArgoCD após Secrets e probe
# =====================================================================
kubectl apply -f k8s/argocd/solidarytech-oci-prod.yaml
kubectl apply -f k8s/argocd/solidarytech-observability-oci.yaml

echo "Bootstrap GitOps concluído."
