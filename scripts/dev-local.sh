#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

ensure_env_file() {
  if [[ ! -f .env ]]; then
    cp .env.example .env
    echo "Created .env from .env.example"
  fi
}

env_value() {
  local key="$1"
  local value
  value="$(awk -F= -v key="$key" '$1 == key {sub(/^[^=]*=/, ""); print; exit}' .env)"
  printf '%s\n' "${value:-$2}"
}

wait_for_health() {
  local service="$1"
  local port="$2"
  local attempt

  for ((attempt = 1; attempt <= 30; attempt++)); do
    if curl --fail --silent --max-time 2 "http://127.0.0.1:${port}/health" >/dev/null; then
      echo "${service} is healthy"
      return 0
    fi
    sleep 2
  done

  echo "Timed out waiting for ${service} on port ${port}" >&2
  docker compose logs --tail=80 "$service" >&2 || true
  return 1
}

smoke_test() {
  local ngo_port volunteer_port donation_port suffix ngo_response volunteer_response donation_response
  ngo_port="$(env_value NGO_HTTP_PORT 8080)"
  volunteer_port="$(env_value VOLUNTEER_HTTP_PORT 8081)"
  donation_port="$(env_value DONATION_HTTP_PORT 8082)"
  suffix="$(date +%s)-$$"

  wait_for_health ngo-service "$ngo_port"
  wait_for_health volunteer-service "$volunteer_port"
  wait_for_health donation-service "$donation_port"

  ngo_response="$(curl --fail --silent --show-error \
    -H 'Content-Type: application/json' \
    -d "{\"name\":\"Local NGO ${suffix}\",\"email\":\"ngo-${suffix}@example.test\",\"city\":\"Local\",\"cause\":\"Development\"}" \
    "http://127.0.0.1:${ngo_port}/ngos")"
  curl --fail --silent --show-error "http://127.0.0.1:${ngo_port}/ngos" |
    grep -F "ngo-${suffix}@example.test" >/dev/null

  volunteer_response="$(curl --fail --silent --show-error \
    -H 'Content-Type: application/json' \
    -d "{\"name\":\"Local Volunteer ${suffix}\",\"email\":\"volunteer-${suffix}@example.test\",\"ngo_id\":1}" \
    "http://127.0.0.1:${volunteer_port}/volunteers")"
  curl --fail --silent --show-error "http://127.0.0.1:${volunteer_port}/volunteers/1" |
    grep -F "volunteer-${suffix}@example.test" >/dev/null

  donation_response="$(curl --fail --silent --show-error \
    -H 'Content-Type: application/json' \
    -d "{\"ngo_id\":1,\"amount\":1.25,\"donor_name\":\"Local Donor ${suffix}\"}" \
    "http://127.0.0.1:${donation_port}/donations")"
  curl --fail --silent --show-error "http://127.0.0.1:${donation_port}/donations" |
    grep -F "Local Donor ${suffix}" >/dev/null

  printf 'Smoke test passed.\nNGO response: %s\nVolunteer response: %s\nDonation response: %s\n' \
    "$ngo_response" "$volunteer_response" "$donation_response"
}

usage() {
  cat <<'EOF'
Usage: ./scripts/dev-local.sh <up|down|reset|logs|ps|smoke-test> [service...]

  up          Build and start the local services
  down        Stop services while preserving data volumes
  reset       Stop services and remove local volumes
  logs        Show recent logs; pass --follow to keep following
  ps          Show service status
  smoke-test  Start services and exercise health and CRUD endpoints
EOF
}

command="${1:-}"
shift || true

case "$command" in
  up)
    ensure_env_file
    docker compose up -d --build
    ;;
  down)
    ensure_env_file
    docker compose down --remove-orphans
    ;;
  reset)
    ensure_env_file
    docker compose down --volumes --remove-orphans
    ;;
  logs)
    ensure_env_file
    docker compose logs --tail=100 "$@"
    ;;
  ps)
    ensure_env_file
    docker compose ps
    ;;
  smoke-test)
    ensure_env_file
    docker compose up -d --build
    smoke_test
    ;;
  -h|--help|help)
    usage
    ;;
  *)
    usage >&2
    exit 2
    ;;
esac
