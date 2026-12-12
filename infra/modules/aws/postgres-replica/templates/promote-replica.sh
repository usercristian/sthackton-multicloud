#!/usr/bin/env bash
set -euo pipefail
set +x

usage() {
  cat <<'EOF'
Uso: solidarytech-pg-promote.sh --confirm-promote

Executa a promoção controlada da réplica lógica PostgreSQL 15 na AWS:
1. Desabilita e remove as subscriptions lógicas (evitando split-brain caso o primário OCI retorne).
2. Remove a proteção default_transaction_read_only nos bancos ngos e donations.
3. Atualiza todas as sequences SERIAL/IDENTITY via setval() com base no MAX(id) replicado.
EOF
}

if [[ "${1:-}" != "--confirm-promote" ]]; then
  usage >&2
  exit 1
fi

if [[ "${EUID}" -ne 0 ]]; then
  echo "ERRO: Execute este script como root (via sudo ou SSM Session Manager)." >&2
  exit 1
fi

if ! systemctl is-active --quiet postgresql; then
  echo "ERRO: Serviço postgresql não está ativo nesta instância." >&2
  exit 1
fi

DATABASES=("ngos" "donations")
PROMOTION_META="/var/lib/postgresql/solidarytech-promoted.meta"

echo "Iniciando promoção controlada da réplica lógica PostgreSQL 15..."

for db in "${DATABASES[@]}"; do
  echo "Processando banco '${db}'..."

  mapfile -t subscriptions < <(
    sudo -u postgres psql -Atq -d "${db}" \
      -c "SELECT subname FROM pg_subscription WHERE subdbid = (SELECT oid FROM pg_database WHERE datname = '${db}');"
  )

  for sub in "${subscriptions[@]}"; do
    [[ -z "${sub}" ]] && continue
    echo "  Encerrando subscription '${sub}' (DISABLE -> slot_name=NONE -> DROP)..."
    sudo -u postgres psql -v ON_ERROR_STOP=1 -d "${db}" <<SQL
ALTER SUBSCRIPTION "${sub}" DISABLE;
ALTER SUBSCRIPTION "${sub}" SET (slot_name = NONE);
DROP SUBSCRIPTION IF EXISTS "${sub}";
SQL
  done

  echo "  Habilitando modo leitura-escrita no banco '${db}'..."
  sudo -u postgres psql -v ON_ERROR_STOP=1 -d postgres \
    -c "ALTER DATABASE \"${db}\" RESET default_transaction_read_only;" >/dev/null

  echo "  Sincronizando sequences via setval() no banco '${db}'..."
  sudo -u postgres psql -v ON_ERROR_STOP=1 -d "${db}" <<'SQL'
DO $$
DECLARE
    rec RECORD;
    max_id BIGINT;
BEGIN
    FOR rec IN
        SELECT
            n.nspname AS schema_name,
            t.relname AS table_name,
            a.attname AS column_name,
            pg_get_serial_sequence(format('%I.%I', n.nspname, t.relname), a.attname) AS seq_name
        FROM pg_class t
        JOIN pg_namespace n ON n.oid = t.relnamespace
        JOIN pg_attribute a ON a.attrelid = t.oid
        WHERE n.nspname = 'public'
          AND t.relkind = 'r'
          AND a.attnum > 0
          AND NOT a.attisdropped
          AND pg_get_serial_sequence(format('%I.%I', n.nspname, t.relname), a.attname) IS NOT NULL
    LOOP
        EXECUTE format('SELECT MAX(%I) FROM %I.%I', rec.column_name, rec.schema_name, rec.table_name)
        INTO max_id;

        IF max_id IS NULL THEN
            PERFORM setval(rec.seq_name, 1, false);
            RAISE NOTICE 'Sequence % ajustada para 1 (is_called=false; tabela vazia).', rec.seq_name;
        ELSE
            PERFORM setval(rec.seq_name, max_id, true);
            RAISE NOTICE 'Sequence % ajustada para % (is_called=true).', rec.seq_name, max_id;
        END IF;
    END LOOP;
END
$$;
SQL
done

PROMOTED_AT_UTC="$(date -u +%FT%TZ)"
cat > "${PROMOTION_META}" <<EOF
PROMOTED_AT_UTC=${PROMOTED_AT_UTC}
PROMOTED_DATABASES=ngos,donations
EOF
chmod 644 "${PROMOTION_META}"

echo "Promoção concluída em ${PROMOTED_AT_UTC}."
echo "Próximos passos operacionais anti-split-brain:"
echo "  1. Confirme que o PostgreSQL primário da OCI está isolado/somente-leitura antes de qualquer failback."
echo "  2. Atualize o endpoint DATABASE_URL das aplicações para esta instância AWS com sslmode=require."
echo "  3. Valide escrita e leitura em /ngos e /donations."
