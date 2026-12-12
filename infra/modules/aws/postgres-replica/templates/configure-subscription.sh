#!/usr/bin/env bash
set -euo pipefail
set +x

CONFIG_FILE="${PG_REPLICA_CONFIG:-/etc/solidarytech/pg-replica.env}"
if [[ -f "${CONFIG_FILE}" ]]; then
  # shellcheck disable=SC1090
  source "${CONFIG_FILE}"
fi

: "${OCI_PRIMARY_HOST:?Defina OCI_PRIMARY_HOST em ${CONFIG_FILE} ou no ambiente}"
: "${OCI_PRIMARY_PORT:=5432}"
: "${OCI_PRIMARY_USER:=solidaryrepl}"
: "${OCI_SSL_MODE:=require}"
: "${AWS_REGION:=us-east-1}"

cleanup() {
  unset REPLICATION_PASSWORD SECRET_PAYLOAD
}
trap cleanup EXIT

case "${OCI_SSL_MODE}" in
  require|verify-ca|verify-full) ;;
  *)
    echo "ERRO: OCI_SSL_MODE inválido (${OCI_SSL_MODE}); use require, verify-ca ou verify-full." >&2
    exit 1
    ;;
esac

if [[ -z "${REPLICATION_PASSWORD:-}" && -n "${REPLICATION_SECRET_ARN:-}" ]]; then
  if ! command -v aws >/dev/null 2>&1; then
    echo "ERRO: AWS CLI não encontrado para ler REPLICATION_SECRET_ARN." >&2
    exit 1
  fi
  SECRET_PAYLOAD=$(aws secretsmanager get-secret-value \
    --region "${AWS_REGION}" \
    --secret-id "${REPLICATION_SECRET_ARN}" \
    --query 'SecretString' \
    --output text)
  if jq -e 'type == "object" and has("password")' <<<"${SECRET_PAYLOAD}" >/dev/null 2>&1; then
    REPLICATION_PASSWORD=$(jq -r '.password' <<<"${SECRET_PAYLOAD}")
  else
    REPLICATION_PASSWORD="${SECRET_PAYLOAD}"
  fi
  unset SECRET_PAYLOAD
fi

if [[ -z "${REPLICATION_PASSWORD:-}" ]]; then
  echo "ERRO: Forneça REPLICATION_PASSWORD em runtime ou configure REPLICATION_SECRET_ARN." >&2
  exit 1
fi

configure_db_subscription() {
  local db_name="$1"
  local pub_name="$2"
  local sub_name="$3"

  local exists
  exists=$(sudo -u postgres psql -Atqc \
    "SELECT 1 FROM pg_subscription WHERE subname = '${sub_name}';" \
    "${db_name}")

  if [[ "${exists}" == "1" ]]; then
    echo "Subscription '${sub_name}' já existe no banco '${db_name}'; atualizando publicação..."
    sudo -u postgres psql -v ON_ERROR_STOP=1 -d "${db_name}" \
      -c "ALTER SUBSCRIPTION ${sub_name} REFRESH PUBLICATION;" >/dev/null
    return 0
  fi

  echo "Criando subscription lógica '${sub_name}' no banco '${db_name}' (sslmode=${OCI_SSL_MODE})..."
  DB_NAME="${db_name}" \
  PUB_NAME="${pub_name}" \
  SUB_NAME="${sub_name}" \
  OCI_PRIMARY_HOST="${OCI_PRIMARY_HOST}" \
  OCI_PRIMARY_PORT="${OCI_PRIMARY_PORT}" \
  OCI_PRIMARY_USER="${OCI_PRIMARY_USER}" \
  OCI_SSL_MODE="${OCI_SSL_MODE}" \
  REPLICATION_PASSWORD="${REPLICATION_PASSWORD}" \
  python3 - <<'PY' | sudo -u postgres psql -v ON_ERROR_STOP=1 -d "${db_name}" >/dev/null
import os

def escape_conninfo(val: str) -> str:
    return val.replace("\\", "\\\\").replace("'", "\\'")

def escape_sql_literal(val: str) -> str:
    return val.replace("'", "''")

conninfo = (
    f"host='{escape_conninfo(os.environ['OCI_PRIMARY_HOST'])}' "
    f"port='{escape_conninfo(os.environ['OCI_PRIMARY_PORT'])}' "
    f"user='{escape_conninfo(os.environ['OCI_PRIMARY_USER'])}' "
    f"password='{escape_conninfo(os.environ['REPLICATION_PASSWORD'])}' "
    f"dbname='{escape_conninfo(os.environ['DB_NAME'])}' "
    f"sslmode='{escape_conninfo(os.environ['OCI_SSL_MODE'])}'"
)

sql = (
    f"CREATE SUBSCRIPTION {os.environ['SUB_NAME']} "
    f"CONNECTION '{escape_sql_literal(conninfo)}' "
    f"PUBLICATION {os.environ['PUB_NAME']} "
    "WITH (copy_data = true, enabled = true, create_slot = true);"
)
print(sql)
PY
  echo "Subscription '${sub_name}' configurada no banco '${db_name}'."
}

configure_db_subscription "ngos" "pub_oci_ngos" "sub_oci_ngos"
configure_db_subscription "donations" "pub_oci_donations" "sub_oci_donations"

echo "Configuração de replicação lógica unidirecional (OCI -> AWS) concluída."
