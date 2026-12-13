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
            log.warning(
                "Falha ao conectar ao PostgreSQL (tentativa %d/%d); aguardando %.1fs.",
                attempt,
                max_attempts,
                delay,
            )
            time.sleep(delay)
            delay *= 2
    log.critical(
        "Erro ao conectar ao PostgreSQL após %d tentativas (%s).",
        max_attempts,
        type(last_error).__name__,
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
    except Exception as e:
        conn.rollback()
        log.error(f"Erro ao criar ONG: {e}")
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
    except Exception as e:
        log.error(f"Erro ao buscar ONGs: {e}")
        return jsonify({"error": "Erro interno"}), 500
    finally:
        pool.putconn(conn)


if __name__ == '__main__':
    port = int(os.getenv("PORT", 8081))
    app.run(host='0.0.0.0', port=port)
