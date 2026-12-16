import importlib
import json
import logging
import sys
from unittest.mock import MagicMock

import psycopg2.pool
import pytest
from flask import Flask
from opentelemetry.instrumentation.psycopg2 import Psycopg2Instrumentor
from opentelemetry.sdk._logs.export import InMemoryLogExporter
from opentelemetry.sdk.metrics.export import MetricExporter, MetricExportResult
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
    InMemorySpanExporter,
)

import telemetry

SECRET = "S3cretPassw0rd"
DATABASE_URL = f"postgresql://ngo_user:{SECRET}@db.internal:5432/ngos"
OTEL_ENV = (
    "OTEL_EXPORTER_OTLP_ENDPOINT",
    "OTEL_EXPORTER_OTLP_PROTOCOL",
    "OTEL_RESOURCE_ATTRIBUTES",
    "OTEL_SERVICE_NAME",
    "POD_IP",
)


class _MemoryMetricExporter(MetricExporter):
    def export(self, metrics_data, timeout_millis=10_000, **kwargs):
        return MetricExportResult.SUCCESS

    def force_flush(self, timeout_millis=10_000):
        return True

    def shutdown(self, timeout_millis=30_000, **kwargs):
        pass


def _reset_telemetry():
    telemetry.shutdown()
    telemetry._initialized = False
    telemetry._shut_down = False
    telemetry._tracer_provider = None
    telemetry._meter_provider = None
    telemetry._logger_provider = None
    root = logging.getLogger()
    for handler in list(root.handlers):
        if getattr(handler, "_ngo_stdout", False) or any(
            isinstance(f, telemetry._ExcludeExportPathFilter) for f in handler.filters
        ):
            root.removeHandler(handler)
    instrumentor = Psycopg2Instrumentor()
    if instrumentor.is_instrumented_by_opentelemetry:
        instrumentor.uninstrument()


@pytest.fixture(autouse=True)
def clean_state(monkeypatch):
    for name in OTEL_ENV:
        monkeypatch.delenv(name, raising=False)
    _reset_telemetry()
    yield
    _reset_telemetry()


@pytest.fixture
def memory_exporters(monkeypatch):
    """Enables telemetry with in-memory exporters instead of OTLP."""
    exporters = {
        "spans": InMemorySpanExporter(),
        "logs": InMemoryLogExporter(),
    }
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://collector.invalid:4318")
    monkeypatch.setattr(
        telemetry,
        "_create_exporters",
        lambda endpoint: (exporters["spans"], _MemoryMetricExporter(), exporters["logs"]),
    )
    return exporters


def _json_lines(text):
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def test_noop_mode_without_endpoint(monkeypatch, capsys):
    def fail(endpoint):
        raise AssertionError("exporters must not be created in no-op mode")

    monkeypatch.setattr(telemetry, "_create_exporters", fail)

    telemetry.init(Flask(__name__))
    logging.getLogger("ngo.test").info("hello")

    assert telemetry._tracer_provider is None
    assert telemetry._meter_provider is None
    assert telemetry._logger_provider is None
    messages = [entry["message"] for entry in _json_lines(capsys.readouterr().out)]
    assert "hello" in messages


def test_init_and_shutdown_are_idempotent(memory_exporters):
    app = Flask(__name__)
    root = logging.getLogger()

    telemetry.init(app)
    handlers_after_first_init = len(root.handlers)
    tracer_provider = telemetry._tracer_provider
    telemetry.init(app)
    telemetry.init(app)

    assert len(root.handlers) == handlers_after_first_init
    assert telemetry._tracer_provider is tracer_provider

    telemetry.shutdown()
    telemetry.shutdown()
    telemetry.shutdown()


class _RecordingProvider:
    def __init__(self, fail=False):
        self.fail = fail
        self.calls = []

    def force_flush(self):
        self.calls.append("force_flush")
        if self.fail:
            raise RuntimeError("flush failure")

    def shutdown(self):
        self.calls.append("shutdown")
        if self.fail:
            raise RuntimeError("shutdown failure")


def test_shutdown_isolates_provider_failures():
    broken = _RecordingProvider(fail=True)
    meter = _RecordingProvider()
    logger = _RecordingProvider()
    telemetry._tracer_provider = broken
    telemetry._meter_provider = meter
    telemetry._logger_provider = logger

    telemetry.shutdown()

    assert broken.calls == ["force_flush", "shutdown"]
    assert meter.calls == ["force_flush", "shutdown"]
    assert logger.calls == ["force_flush", "shutdown"]


def test_parse_resource_attributes():
    parsed = telemetry.parse_resource_attributes(
        " deployment.environment=oci-prod , team=ngo%20core,malformed,=empty-key,"
    )
    assert parsed == {"deployment.environment": "oci-prod", "team": "ngo core"}
    assert telemetry.parse_resource_attributes(None) == {}
    assert telemetry.parse_resource_attributes("") == {}


def test_resource_attributes_and_unique_instance_id(monkeypatch):
    monkeypatch.setenv("OTEL_RESOURCE_ATTRIBUTES", "deployment.environment=oci-prod")
    monkeypatch.setenv("POD_IP", "10.0.0.7")
    monkeypatch.setattr(telemetry.socket, "gethostname", lambda: "ngo-pod")

    monkeypatch.setattr(telemetry.os, "getpid", lambda: 101)
    first = telemetry.build_resource_attributes()
    monkeypatch.setattr(telemetry.os, "getpid", lambda: 102)
    second = telemetry.build_resource_attributes()

    assert first["deployment.environment"] == "oci-prod"
    assert first["service.name"] == "ngo-service"
    assert first["k8s.pod.ip"] == "10.0.0.7"
    assert first["service.instance.id"] == "ngo-pod-101"
    assert second["service.instance.id"] == "ngo-pod-102"


def test_service_name_override(monkeypatch):
    monkeypatch.setenv("OTEL_SERVICE_NAME", "custom-name")
    assert telemetry.build_resource_attributes()["service.name"] == "custom-name"


def test_json_log_contains_trace_context(capsys):
    telemetry.init(Flask(__name__))
    tracer = TracerProvider().get_tracer("test")

    with tracer.start_as_current_span("operation") as span:
        logging.getLogger("ngo.test").info("inside span")
        context = span.get_span_context()

    entries = [e for e in _json_lines(capsys.readouterr().out) if e["message"] == "inside span"]
    assert len(entries) == 1
    entry = entries[0]
    assert set(entry) >= {"timestamp", "level", "logger", "message", "trace_id", "span_id"}
    assert entry["level"] == "INFO"
    assert entry["logger"] == "ngo.test"
    assert entry["trace_id"] == format(context.trace_id, "032x")
    assert entry["span_id"] == format(context.span_id, "016x")


def test_json_log_without_span_has_no_trace_context(capsys):
    telemetry.init(Flask(__name__))
    logging.getLogger("ngo.test").info("outside span")

    entry = next(e for e in _json_lines(capsys.readouterr().out) if e["message"] == "outside span")
    assert "trace_id" not in entry
    assert "span_id" not in entry


def test_export_path_logs_are_not_forwarded_to_otlp(memory_exporters):
    telemetry.init(Flask(__name__))

    logging.getLogger("urllib3.connectionpool").error("export path error")
    logging.getLogger("opentelemetry.sdk").error("sdk error")
    logging.getLogger("ngo.test").error("application error")
    telemetry._logger_provider.force_flush()

    bodies = [item.log_record.body for item in memory_exporters["logs"].get_finished_logs()]
    assert "application error" in bodies
    assert "export path error" not in bodies
    assert "sdk error" not in bodies
    assert logging.getLogger("urllib3").level == logging.WARNING
    assert logging.getLogger("requests").level == logging.WARNING
    assert logging.getLogger("opentelemetry").level == logging.WARNING


class _FakeCursor:
    def __init__(self, cursor_factory=None):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, query, params=None):
        pass

    def fetchall(self):
        return []


class _FakeConnection:
    def cursor(self, cursor_factory=None):
        return _FakeCursor(cursor_factory)


class _FakePool:
    def __init__(self, minconn, maxconn, dsn=None):
        pass

    def getconn(self):
        return _FakeConnection()

    def putconn(self, conn):
        pass


@pytest.fixture
def app_module(monkeypatch, memory_exporters, capsys):
    monkeypatch.setenv("DATABASE_URL", DATABASE_URL)
    monkeypatch.setenv("OTEL_RESOURCE_ATTRIBUTES", "deployment.environment=test")
    monkeypatch.setattr(psycopg2.pool, "SimpleConnectionPool", _FakePool)
    sys.modules.pop("app", None)
    module = importlib.import_module("app")
    # Startup logs (telemetry and pool initialization) are kept for the
    # credential leak assertions.
    module.startup_stdout = capsys.readouterr().out
    yield module
    sys.modules.pop("app", None)


def test_health_is_not_traced_but_ngos_is(app_module, memory_exporters):
    client = app_module.app.test_client()

    assert client.get("/health").status_code == 200
    assert client.get("/ngos").status_code == 200
    telemetry._tracer_provider.force_flush()

    spans = memory_exporters["spans"].get_finished_spans()
    routes = [span.attributes.get("http.route") for span in spans]
    assert "/ngos" in routes
    assert "/health" not in routes
    assert all("/health" not in str(span.attributes.get("http.target", "")) for span in spans)


def test_create_ngo_uses_database_pool_and_returns_created_record(app_module, monkeypatch):
    record = {
        "id": 42,
        "name": "Local NGO",
        "email": "ngo-test@example.test",
        "cause": "Education",
        "city": "Sao Paulo",
    }
    cursor = MagicMock()
    cursor.fetchone.return_value = record
    connection = MagicMock()
    connection.cursor.return_value.__enter__.return_value = cursor
    pool = MagicMock()
    pool.getconn.return_value = connection
    monkeypatch.setattr(app_module, "pool", pool)

    response = app_module.app.test_client().post(
        "/ngos",
        json={
            "name": "Local NGO",
            "email": "ngo-test@example.test",
            "cause": "Education",
            "city": "Sao Paulo",
        },
    )

    assert response.status_code == 201
    assert response.get_json() == record
    cursor.execute.assert_called_once_with(
        "INSERT INTO ngos (name, email, cause, city) VALUES (%s, %s, %s, %s) RETURNING *",
        ("Local NGO", "ngo-test@example.test", "Education", "Sao Paulo"),
    )
    connection.commit.assert_called_once()
    pool.putconn.assert_called_once_with(connection)


def test_list_ngos_returns_database_records(app_module, monkeypatch):
    records = [
        {
            "id": 42,
            "name": "Local NGO",
            "email": "ngo-test@example.test",
            "cause": "Education",
            "city": "Sao Paulo",
        }
    ]
    cursor = MagicMock()
    cursor.fetchall.return_value = records
    connection = MagicMock()
    connection.cursor.return_value.__enter__.return_value = cursor
    pool = MagicMock()
    pool.getconn.return_value = connection
    monkeypatch.setattr(app_module, "pool", pool)

    response = app_module.app.test_client().get("/ngos")

    assert response.status_code == 200
    assert response.get_json() == records
    cursor.execute.assert_called_once_with("SELECT * FROM ngos ORDER BY id DESC")
    pool.putconn.assert_called_once_with(connection)


def test_database_credentials_are_not_leaked(app_module, memory_exporters, capsys):
    client = app_module.app.test_client()
    client.get("/ngos")
    telemetry._tracer_provider.force_flush()
    telemetry._logger_provider.force_flush()

    stdout = app_module.startup_stdout + capsys.readouterr().out
    assert "Pool de conex" in stdout
    assert SECRET not in stdout

    spans = memory_exporters["spans"].get_finished_spans()
    assert spans
    for span in spans:
        assert SECRET not in json.dumps(dict(span.resource.attributes), default=str)
        assert SECRET not in json.dumps(dict(span.attributes), default=str)

    for item in memory_exporters["logs"].get_finished_logs():
        assert SECRET not in str(item.log_record.body)
        assert SECRET not in json.dumps(dict(item.log_record.resource.attributes), default=str)


def test_init_db_pool_retries_and_injects_timeouts(app_module, monkeypatch):
    calls = []

    class _FlakyPool:
        def __init__(self, minconn, maxconn, dsn=None):
            calls.append(dsn)
            if len(calls) < 3:
                raise psycopg2.OperationalError("connection refused")

    monkeypatch.setattr(app_module, "SimpleConnectionPool", _FlakyPool)
    monkeypatch.setattr(app_module.time, "sleep", lambda _: None)

    created = app_module.init_db_pool(DATABASE_URL, max_attempts=5, base_delay=0.01)
    assert isinstance(created, _FlakyPool)
    assert len(calls) == 3
    assert "connect_timeout=5" in calls[0]
    assert "options=-c%20statement_timeout%3D10000" in calls[0]
    assert "-c+statement_timeout" not in calls[0]


@pytest.mark.parametrize(
    ("message", "reason"),
    [
        ("SCRAM authentication failed", "auth_failed"),
        ("password authentication failed for user solidaryadmin", "auth_failed"),
        ("fe_sendauth: no password supplied", "auth_failed"),
        ("connection timed out", "network_timeout"),
        ("timeout expired", "network_timeout"),
        ("server requires SSL", "ssl_handshake"),
        ("no pg_hba.conf entry for host 10.20.1.87, no encryption", "ssl_handshake"),
        ("connection to server at 10.20.1.143, port 5432 failed: Connection refused", "connection_refused"),
        ('could not translate host name "db.invalid": Name or service not known', "dns_resolution"),
        ('invalid dsn: missing "=" after "bad" in connection info string', "invalid_dsn"),
        ('FATAL: unrecognized configuration parameter "+statement_timeout"', "invalid_db_option"),
        ("canceling statement due to statement timeout", "statement_timeout"),
        ("cannot execute UPDATE in a read-only transaction", "read_only_transaction"),
    ],
)
def test_db_error_details_classify_without_returning_driver_message(
    app_module, message, reason
):
    error = psycopg2.OperationalError(message)

    error_class, error_reason = app_module._db_error_details(error)

    assert error_class == "OperationalError"
    assert error_reason == reason
    assert message not in error_class + error_reason


def test_init_db_pool_logs_sanitized_authentication_failure(
    app_module, monkeypatch, caplog
):
    secret = "db-password-must-not-be-logged"

    def fail_pool(*args, **kwargs):
        raise psycopg2.OperationalError(
            f"SCRAM authentication failed for password={secret}"
        )

    monkeypatch.setattr(app_module, "SimpleConnectionPool", fail_pool)

    with caplog.at_level(logging.WARNING):
        with pytest.raises(psycopg2.OperationalError):
            app_module.init_db_pool(DATABASE_URL, max_attempts=1)

    assert "classe=OperationalError" in caplog.text
    assert "motivo=auth_failed" in caplog.text
    assert secret not in caplog.text
    assert SECRET not in caplog.text


def test_init_db_pool_rejects_malformed_dsn_without_leaking_credentials(
    app_module, caplog
):
    secret = "unencoded#secret@pwd"
    malformed_dsn = f"postgresql://solidaryadmin:{secret}@10.20.1.143:badport/ngos"

    with caplog.at_level(logging.WARNING):
        with pytest.raises(ValueError):
            app_module.init_db_pool(malformed_dsn, max_attempts=3)

    assert "classe=ValueError" in caplog.text
    assert "motivo=invalid_dsn" in caplog.text
    assert secret not in caplog.text
