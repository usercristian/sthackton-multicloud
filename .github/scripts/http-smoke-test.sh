#!/usr/bin/env bash
set -euo pipefail
set +x

BASE_URL="${BASE_URL:-}"
MODE="${MODE:-dr-smoke}"
ITERATIONS="${ITERATIONS:-15}"
ALLOW_VOLUNTEERS_DEGRADED="${ALLOW_VOLUNTEERS_DEGRADED:-false}"
RETRY_ATTEMPTS="${RETRY_ATTEMPTS:-6}"
RETRY_DELAY_SECONDS="${RETRY_DELAY_SECONDS:-5}"
TARGET_SERVICE="${TARGET_SERVICE:-}"
OUTPUT_FILE="${OUTPUT_FILE:-${GITHUB_OUTPUT:-}}"
SUMMARY_FILE="${SUMMARY_FILE:-${GITHUB_STEP_SUMMARY:-}}"
RUN_ID="${GITHUB_RUN_ID:-local}"
RUN_ATTEMPT="${GITHUB_RUN_ATTEMPT:-1}"
TEMP_DIR="${RUNNER_TEMP:-/tmp}"

usage() {
  cat <<'EOF'
Uso: http-smoke-test.sh [opcoes]
Opcoes (ou variaveis de ambiente equivalentes):
  --base-url URL                  URL base HTTP do Ingress (BASE_URL)
  --mode MODE                     dr-smoke | smoke-apm | health-only (MODE)
  --iterations N                  Ciclos POST/GET em smoke-apm, 1..50 (ITERATIONS)
  --allow-volunteers-degraded     Permite HTTP != 200 em GET /volunteers/1 no dr-smoke
  --retry-attempts N              Tentativas com backoff para checks GET (RETRY_ATTEMPTS)
  --retry-delay-seconds N         Atraso base em segundos entre tentativas (RETRY_DELAY_SECONDS)
  --target-service NAME           Servico alvo em health-only (ngo-service|donation-service|volunteer-service)
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --base-url) BASE_URL="$2"; shift 2 ;;
    --mode) MODE="$2"; shift 2 ;;
    --iterations) ITERATIONS="$2"; shift 2 ;;
    --allow-volunteers-degraded) ALLOW_VOLUNTEERS_DEGRADED="true"; shift ;;
    --retry-attempts) RETRY_ATTEMPTS="$2"; shift 2 ;;
    --retry-delay-seconds) RETRY_DELAY_SECONDS="$2"; shift 2 ;;
    --target-service) TARGET_SERVICE="$2"; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "ERRO: argumento desconhecido: $1" >&2; usage >&2; exit 1 ;;
  esac
done

BASE_URL="${BASE_URL%/}"
if [[ -z "${BASE_URL}" ]]; then
  echo "ERRO: BASE_URL nao informado para validacao HTTP." >&2
  exit 1
fi

if [[ ! "${RETRY_ATTEMPTS}" =~ ^[0-9]+$ ]] || (( RETRY_ATTEMPTS < 1 || RETRY_ATTEMPTS > 30 )); then
  echo "ERRO: RETRY_ATTEMPTS deve ser um inteiro entre 1 e 30." >&2
  exit 1
fi

if [[ ! "${RETRY_DELAY_SECONDS}" =~ ^[0-9]+$ ]] || (( RETRY_DELAY_SECONDS < 1 || RETRY_DELAY_SECONDS > 60 )); then
  echo "ERRO: RETRY_DELAY_SECONDS deve ser um inteiro entre 1 e 60." >&2
  exit 1
fi

write_output() {
  local key="$1"
  local value="$2"
  if [[ -n "${OUTPUT_FILE}" ]]; then
    printf '%s=%s\n' "${key}" "${value}" >> "${OUTPUT_FILE}"
  fi
}

append_summary() {
  if [[ -n "${SUMMARY_FILE}" ]]; then
    cat >> "${SUMMARY_FILE}"
  else
    cat >/dev/null
  fi
}

check_code_once() {
  local path="$1"
  local code
  code=$(curl -sS -o /dev/null -w '%{http_code}' --connect-timeout 5 --max-time 15 "${BASE_URL}${path}" || printf '000')
  if [[ ! "${code}" =~ ^[0-9]{3}$ ]]; then
    code="000"
  fi
  printf '%s' "${code}"
}

check_code_with_retry() {
  local path="$1"
  local expected="${2:-200}"
  local attempt=1
  local code="000"
  local delay

  while (( attempt <= RETRY_ATTEMPTS )); do
    code=$(check_code_once "${path}")
    if [[ "${code}" == "${expected}" ]]; then
      printf '%s' "${code}"
      return 0
    fi
    if (( attempt < RETRY_ATTEMPTS )); then
      delay=$(( RETRY_DELAY_SECONDS * attempt ))
      if (( delay > 30 )); then
        delay=30
      fi
      echo "Tentativa ${attempt}/${RETRY_ATTEMPTS} para GET ${path} retornou HTTP ${code} (esperado ${expected}); aguardando ${delay}s..." >&2
      sleep "${delay}"
    fi
    attempt=$(( attempt + 1 ))
  done

  printf '%s' "${code}"
  return 0
}

http_request() {
  local method="$1"
  local url="$2"
  local payload="${3:-}"
  local response_file status curl_status status_number delay
  local attempt=1
  local -a curl_args

  while (( attempt <= RETRY_ATTEMPTS )); do
    response_file=$(mktemp "${TEMP_DIR}/http-response.XXXXXX")
    curl_args=(
      --silent
      --show-error
      --connect-timeout 5
      --max-time 20
      --output "${response_file}"
      --write-out '%{http_code}'
    )
    if [[ "${method}" == "POST" ]]; then
      curl_args+=(--header 'Content-Type: application/json' --data "${payload}")
    fi
    if status=$(curl "${curl_args[@]}" --request "${method}" "${url}"); then
      curl_status=0
    else
      curl_status=$?
    fi
    status="${status:-000}"
    if [[ ! "${status}" =~ ^[0-9]{3}$ ]]; then
      status="000"
    fi
    status_number=$((10#${status}))

    if (( curl_status == 0 && status_number >= 200 && status_number < 300 )); then
      cat "${response_file}"
      rm -f -- "${response_file}"
      return 0
    fi

    # Retry apenas em falhas transitorias de rede/timeout (curl != 0, HTTP 000) ou 502/503/504
    local retryable=0
    if (( curl_status != 0 )) || [[ "${status}" == "000" || "${status}" == "502" || "${status}" == "503" || "${status}" == "504" ]]; then
      retryable=1
    fi

    if (( retryable == 1 && attempt < RETRY_ATTEMPTS )); then
      delay=$(( RETRY_DELAY_SECONDS * attempt ))
      if (( delay > 30 )); then
        delay=30
      fi
      echo "Tentativa ${attempt}/${RETRY_ATTEMPTS} falhou em ${method} ${url} (curl=${curl_status}, HTTP=${status}); aguardando ${delay}s..." >&2
      rm -f -- "${response_file}"
      sleep "${delay}"
      attempt=$(( attempt + 1 ))
      continue
    fi

    echo "HTTP ${method} ${url} -> ${status} (curl=${curl_status})" >&2
    cat "${response_file}" >&2
    rm -f -- "${response_file}"
    return 1
  done
}

case "${MODE}" in
  health-only)
    declare -a health_paths=()
    if [[ -z "${TARGET_SERVICE}" ]]; then
      health_paths=("/ngos/health" "/donations/health" "/volunteers/health")
    else
      case "${TARGET_SERVICE}" in
        ngo-service) health_paths=("/ngos/health") ;;
        donation-service) health_paths=("/donations/health") ;;
        volunteer-service) health_paths=("/volunteers/health") ;;
        *)
          echo "ERRO: TARGET_SERVICE invalido para health-only: ${TARGET_SERVICE}" >&2
          exit 1
          ;;
      esac
    fi

    failed=0
    summary_rows=""
    for path in "${health_paths[@]}"; do
      code=$(check_code_with_retry "${path}" "200")
      summary_rows+="| \`GET ${path}\` | \`${code}\` |"$'\n'
      echo "GET ${path} -> HTTP ${code}"
      if [[ "${code}" != "200" ]]; then
        failed=1
      fi
    done

    {
      echo "### Validacao de Health Check"
      echo
      echo "| Rota | HTTP Status |"
      echo "|---|---|"
      printf '%s' "${summary_rows}"
      echo
    } | append_summary

    if (( failed != 0 )); then
      write_output "result" "failed"
      echo "ERRO: Um ou mais endpoints de health nao responderam HTTP 200." >&2
      exit 1
    fi
    write_output "result" "passed"
    exit 0
    ;;

  dr-smoke)
    NGO_HEALTH=$(check_code_with_retry "/ngos/health" "200")
    NGO_LIST=$(check_code_with_retry "/ngos" "200")
    DONATION_HEALTH=$(check_code_with_retry "/donations/health" "200")
    DONATION_LIST=$(check_code_with_retry "/donations" "200")
    VOLUNTEER_HEALTH=$(check_code_with_retry "/volunteers/health" "200")
    if [[ "${ALLOW_VOLUNTEERS_DEGRADED}" == "true" ]]; then
      VOLUNTEER_LIST=$(check_code_once "/volunteers/1")
    else
      VOLUNTEER_LIST=$(check_code_with_retry "/volunteers/1" "200")
    fi

    {
      echo "### Smoke Tests Pos-Failover"
      echo
      echo "| Rota | HTTP Status |"
      echo "|---|---|"
      printf '| `GET /ngos/health` | `%s` |\n' "${NGO_HEALTH}"
      printf '| `GET /ngos` | `%s` |\n' "${NGO_LIST}"
      printf '| `GET /donations/health` | `%s` |\n' "${DONATION_HEALTH}"
      printf '| `GET /donations` | `%s` |\n' "${DONATION_LIST}"
      printf '| `GET /volunteers/health` | `%s` |\n' "${VOLUNTEER_HEALTH}"
      printf '| `GET /volunteers/1` | `%s` |\n' "${VOLUNTEER_LIST}"
      echo
    } | append_summary

    if [[ "${NGO_HEALTH}" != "200" || "${NGO_LIST}" != "200" || \
          "${DONATION_HEALTH}" != "200" || "${DONATION_LIST}" != "200" || \
          "${VOLUNTEER_HEALTH}" != "200" ]]; then
      write_output "result" "failed"
      echo "ERRO: Falha nos smoke tests obrigatorios em /ngos, /donations ou /volunteers/health." >&2
      exit 1
    fi

    if [[ "${VOLUNTEER_LIST}" != "200" && "${ALLOW_VOLUNTEERS_DEGRADED}" != "true" ]]; then
      write_output "result" "failed"
      echo "ERRO: GET /volunteers/1 retornou HTTP ${VOLUNTEER_LIST}." >&2
      exit 1
    fi

    write_output "ngo_id" "1"
    write_output "result" "passed"
    exit 0
    ;;

  smoke-apm)
    if [[ ! "${ITERATIONS}" =~ ^[0-9]+$ ]] || (( ITERATIONS < 1 || ITERATIONS > 50 )); then
      echo "ERRO: ITERATIONS deve ser um inteiro entre 1 e 50." >&2
      exit 1
    fi

    CALLS=0
    LAST_NGO_ID=""
    for iteration in $(seq 1 "${ITERATIONS}"); do
      TEST_ID="${RUN_ID}-${RUN_ATTEMPT}-${iteration}"
      NGO_PAYLOAD=$(jq -nc \
        --arg name "APM smoke NGO ${TEST_ID}" \
        --arg email "apm-ngo-${TEST_ID}@example.test" \
        '{name: $name, email: $email, cause: "APM smoke", city: "CI"}')
      NGO_RESPONSE=$(http_request POST "${BASE_URL}/ngos" "${NGO_PAYLOAD}")
      NGO_ID=$(jq -er '.id | select(type == "number")' <<<"${NGO_RESPONSE}")
      http_request GET "${BASE_URL}/ngos" | jq -e 'type == "array"' >/dev/null

      VOLUNTEER_PAYLOAD=$(jq -nc \
        --arg name "APM smoke volunteer ${TEST_ID}" \
        --arg email "apm-volunteer-${TEST_ID}@example.test" \
        --argjson ngo_id "${NGO_ID}" \
        '{name: $name, email: $email, ngo_id: $ngo_id}')
      http_request POST "${BASE_URL}/volunteers" "${VOLUNTEER_PAYLOAD}" \
        | jq -e '.volunteer_id | type == "string" and length > 0' >/dev/null
      http_request GET "${BASE_URL}/volunteers/${NGO_ID}" | jq -e 'type == "array"' >/dev/null

      DONATION_PAYLOAD=$(jq -nc \
        --argjson ngo_id "${NGO_ID}" \
        --arg donor_name "APM smoke donor ${TEST_ID}" \
        '{ngo_id: $ngo_id, amount: 1.25, donor_name: $donor_name}')
      http_request POST "${BASE_URL}/donations" "${DONATION_PAYLOAD}" \
        | jq -e '.status == "APPROVED"' >/dev/null
      http_request GET "${BASE_URL}/donations" | jq -e 'type == "array"' >/dev/null

      CALLS=$((CALLS + 6))
      LAST_NGO_ID="${NGO_ID}"
      sleep 1
    done

    {
      echo "### Validacao HTTP e Trafego APM"
      echo
      printf -- '- Base URL: `%s`\n' "${BASE_URL}"
      printf -- '- Ciclos executados: `%s` (`%s` requisicoes HTTP 2xx)\n' "${ITERATIONS}" "${CALLS}"
      echo
    } | append_summary

    write_output "ngo_id" "${LAST_NGO_ID}"
    write_output "result" "passed"
    exit 0
    ;;

  *)
    echo "ERRO: MODE invalido: ${MODE}. Use dr-smoke, smoke-apm ou health-only." >&2
    exit 1
    ;;
esac
