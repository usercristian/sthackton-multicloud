import logging
import os
import sys
import time
import uuid

import boto3
from botocore.config import Config
from dotenv import load_dotenv
from flask import Flask, jsonify, request

import telemetry

log = logging.getLogger(__name__)

load_dotenv()

app = Flask(__name__)
telemetry.init(app)

AWS_REGION = os.getenv("AWS_REGION", "us-east-1")
DYNAMODB_TABLE = os.getenv("AWS_DYNAMODB_TABLE")
AWS_ENDPOINT_URL = os.getenv("AWS_ENDPOINT_URL") or None

DYNAMODB_CLIENT_CONFIG = Config(
    connect_timeout=5,
    read_timeout=10,
    retries={"max_attempts": 3, "mode": "standard"},
)
DYNAMODB_STARTUP_MAX_ATTEMPTS = 5
DYNAMODB_STARTUP_BASE_DELAY_SECONDS = 2.0

if not DYNAMODB_TABLE:
    log.critical("Erro: AWS_DYNAMODB_TABLE não definida.")
    sys.exit(1)


def init_dynamodb_table(
    region_name: str,
    table_name: str,
    endpoint_url: str | None = None,
    max_attempts: int = DYNAMODB_STARTUP_MAX_ATTEMPTS,
    base_delay: float = DYNAMODB_STARTUP_BASE_DELAY_SECONDS,
):
    """Initialize DynamoDB Table resource with timeouts and bounded startup retry."""
    delay = base_delay
    last_error = None
    for attempt in range(1, max_attempts + 1):
        try:
            resource = boto3.resource(
                "dynamodb",
                region_name=region_name,
                endpoint_url=endpoint_url,
                config=DYNAMODB_CLIENT_CONFIG,
            )
            resolved_table = resource.Table(table_name)
            log.info(f"Conectado à tabela DynamoDB: {table_name}")
            return resource, resolved_table
        except Exception as exc:
            last_error = exc
            if attempt == max_attempts:
                break
            log.warning(
                "Falha ao inicializar cliente DynamoDB (tentativa %d/%d); aguardando %.1fs.",
                attempt,
                max_attempts,
                delay,
            )
            time.sleep(delay)
            delay *= 2
    log.critical(
        "Falha ao conectar no DynamoDB após %d tentativas (%s).",
        max_attempts,
        type(last_error).__name__,
    )
    raise last_error


try:
    dynamodb, table = init_dynamodb_table(AWS_REGION, DYNAMODB_TABLE, AWS_ENDPOINT_URL)
except Exception:
    sys.exit(1)


@app.route('/health')
def health():
    return jsonify({"status": "ok", "service": "volunteer-service"})


@app.route('/volunteers', methods=['POST'])
def register_volunteer():
    data = request.get_json()
    if not data or not all(k in data for k in ('name', 'email', 'ngo_id')):
        return jsonify({"error": "Campos obrigatórios ausentes"}), 400

    volunteer_id = str(uuid.uuid4())
    item = {
        'id': volunteer_id,
        'volunteer_id': volunteer_id,
        'name': data['name'],
        'email': data['email'],
        'ngo_id': int(data['ngo_id']),
        'registered_at': str(int(time.time()))
    }

    try:
        table.put_item(Item=item)
        return jsonify(item), 201
    except Exception as e:
        log.error(f"Erro ao salvar voluntário no DynamoDB: {e}")
        return jsonify({"error": "Erro interno ao processar dados"}), 500


@app.route('/volunteers/<int:ngo_id>', methods=['GET'])
def get_volunteers_by_ngo(ngo_id):
    try:
        response = table.scan(
            FilterExpression=boto3.dynamodb.conditions.Attr('ngo_id').eq(ngo_id)
        )
        return jsonify(response.get('Items', [])), 200
    except Exception as e:
        log.error(f"Erro ao buscar dados no DynamoDB: {e}")
        return jsonify({"error": "Erro interno"}), 500


if __name__ == '__main__':
    port = int(os.getenv("PORT", 8083))
    app.run(host='0.0.0.0', port=port)
