import logging
import os
import sys
import time
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import psycopg2
from dotenv import load_dotenv
from flask import Flask, jsonify, request
from psycopg2.extras import RealDictCursor
from psycopg2.pool import SimpleConnectionPool

import telemetry

log = logging.getLogger(__name__)

load_dotenv()

app = Flask(__name__)
telemetry.init(app)

DB_CONNECT_TIMEOUT_SECONDS = 5
DB_STATEMENT_TIMEOUT_MS = 10000
DB_STARTUP_MAX_ATTEMPTS = 5
DB_STARTUP_BASE_DELAY_SECONDS = 2.0


def _db_error_details(exc: Exception) -> tuple[str, str]:
    """Return safe database error metadata without logging driver messages."""
    error_class = type(exc).__name__
    if not error_class.isidentifier():
        error_class = "DatabaseError"

    sqlstate = getattr(exc, "pgcode", None)
    if sqlstate == "28P01" or sqlstate == "28000":
        return error_class, "authentication_failed"
    if sqlstate == "25006":
        return error_class, "read_only_transaction"
    if isinstance(sqlstate, str) and sqlstate.startswith("08"):
        return error_class, "connection_failure"

    message = str(exc).casefold()
    if "read-only transaction" in message or "read only transaction" in message:
        return error_class, "read_only_transaction"
    if "password authentication failed" in message or "scram" in message:
        return error_class, "authentication_failed"
    if "no encryption" in message or "ssl" in message or "tls" in message:
        return error_class, "ssl_tls_failure"
    if "timeout" in message or "timed out" in message:
        return error_class, "network_timeout"
    if "no pg_hba.conf entry" in message:
        return error_class, "pg_hba_rejected"
    return error_class, "database_operational_error"


def _with_db_timeouts(
    dsn: str,
    connect_timeout: int = DB_CONNECT_TIMEOUT_SECONDS,
    statement_timeout_ms: int = DB_STATEMENT_TIMEOUT_MS,
) -> str:
    """Attach safe connect_timeout and statement_timeout params to PostgreSQL URIs."""
    if not dsn.startswith(("postgres://", "postgresql://")):
        return dsn
    parts = urlsplit(dsn)
    params = dict(parse_qsl(parts.query, keep_blank_values=True))
    params.setdefault("connect_timeout", str(connect_timeout))
    params.setdefault("options", f"-c statement_timeout={statement_timeout_ms}")
    return urlunsplit(
        (parts.scheme, parts.netloc, parts.path, urlencode(params), parts.fragment)
    )


def init_db_pool(
    dsn: str,
    max_attempts: int = DB_STARTUP_MAX_ATTEMPTS,
    base_delay: float = DB_STARTUP_BASE_DELAY_SECONDS,
):
    """Initialize PostgreSQL connection pool with bounded exponential backoff."""
    configured_dsn = _with_db_timeouts(dsn)
    delay = base_delay
    last_error = None
    for attempt in range(1, max_attempts + 1):
        try:
            created_pool = SimpleConnectionPool(1, 10, dsn=configured_dsn)
            log.info("Pool de conexões com o PostgreSQL (ngo-service) inicializado.")
            return created_pool
        except Exception as exc:
            last_error = exc
            if attempt == max_attempts:
                break
            error_class, reason = _db_error_details(exc)
            log.warning(
                "Falha ao conectar ao PostgreSQL (tentativa %d/%d; classe=%s; motivo=%s); aguardando %.1fs.",
                attempt,
                max_attempts,
                error_class,
                reason,
                delay,
            )
            time.sleep(delay)
            delay *= 2
    error_class, reason = _db_error_details(last_error)
    log.critical(
        "Erro ao conectar ao PostgreSQL após %d tentativas (classe=%s; motivo=%s).",
        max_attempts,
        error_class,
        reason,
    )
    raise last_error


DATABASE_URL = os.getenv("DATABASE_URL")
if not DATABASE_URL:
    log.critical("Erro: DATABASE_URL não definida.")
    sys.exit(1)

try:
    pool = init_db_pool(DATABASE_URL)
except Exception:
    sys.exit(1)


@app.route('/health')
def health():
    return jsonify({"status": "ok", "service": "ngo-service"})


@app.route('/ngos', methods=['POST'])
def create_ngo():
    data = request.get_json()
    if not data or not all(k in data for k in ('name', 'email', 'cause', 'city')):
        return jsonify({"error": "Campos obrigatórios ausentes"}), 400

    conn = pool.getconn()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                "INSERT INTO ngos (name, email, cause, city) VALUES (%s, %s, %s, %s) RETURNING *",
                (data['name'], data['email'], data['cause'], data['city'])
            )
            new_ngo = cur.fetchone()
            conn.commit()
            return jsonify(new_ngo), 201
    except psycopg2.IntegrityError:
        conn.rollback()
        return jsonify({"error": "E-mail já cadastrado"}), 409
    except Exception as exc:
        conn.rollback()
        error_class, reason = _db_error_details(exc)
        log.error("Erro ao criar ONG (classe=%s; motivo=%s).", error_class, reason)
        return jsonify({"error": "Erro interno"}), 500
    finally:
        pool.putconn(conn)


@app.route('/ngos', methods=['GET'])
def get_ngos():
    conn = pool.getconn()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("SELECT * FROM ngos ORDER BY id DESC")
            return jsonify(cur.fetchall()), 200
    except Exception as exc:
        error_class, reason = _db_error_details(exc)
        log.error("Erro ao buscar ONGs (classe=%s; motivo=%s).", error_class, reason)
        return jsonify({"error": "Erro interno"}), 500
    finally:
        pool.putconn(conn)


if __name__ == '__main__':
    port = int(os.getenv("PORT", 8081))
    app.run(host='0.0.0.0', port=port)
