import importlib
import json
import logging
import sys
from unittest.mock import Mock, patch

import pytest
from botocore.stub import ANY, Stubber
from flask import Flask
from opentelemetry.instrumentation.botocore import BotocoreInstrumentor
from opentelemetry.sdk._logs.export import InMemoryLogExporter
from opentelemetry.sdk.metrics.export import MetricExporter, MetricExportResult
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
    InMemorySpanExporter,
)

import telemetry

ACCESS_KEY = "AKIAEXAMPLETESTKEY01"
SECRET_KEY = "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY"
VOLUNTEER_EMAIL = "volunteer@example.org"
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
        if getattr(handler, "_service_stdout", False) or any(
            isinstance(f, telemetry._ExcludeExportPathFilter) for f in handler.filters
        ):
            root.removeHandler(handler)
    instrumentor = BotocoreInstrumentor()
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
    logging.getLogger("volunteer.test").info("hello")

    assert telemetry._tracer_provider is None
    assert telemetry._meter_provider is None
    assert telemetry._logger_provider is None
    assert not BotocoreInstrumentor().is_instrumented_by_opentelemetry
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


def test_resource_attributes_and_unique_instance_id(monkeypatch):
    monkeypatch.setenv(
        "OTEL_RESOURCE_ATTRIBUTES", "deployment.environment=oci-prod,malformed"
    )
    monkeypatch.setenv("POD_IP", "10.0.0.8")
    monkeypatch.setattr(telemetry.socket, "gethostname", lambda: "volunteer-pod")

    monkeypatch.setattr(telemetry.os, "getpid", lambda: 201)
    first = telemetry.build_resource_attributes()
    monkeypatch.setattr(telemetry.os, "getpid", lambda: 202)
    second = telemetry.build_resource_attributes()

    assert first["deployment.environment"] == "oci-prod"
    assert "malformed" not in first
    assert first["service.name"] == "volunteer-service"
    assert first["k8s.pod.ip"] == "10.0.0.8"
    assert first["service.instance.id"] == "volunteer-pod-201"
    assert second["service.instance.id"] == "volunteer-pod-202"


def test_json_log_contains_trace_context(capsys):
    telemetry.init(Flask(__name__))
    tracer = TracerProvider().get_tracer("test")

    with tracer.start_as_current_span("operation") as span:
        logging.getLogger("volunteer.test").info("inside span")
        context = span.get_span_context()

    entry = next(
        e for e in _json_lines(capsys.readouterr().out) if e["message"] == "inside span"
    )
    assert set(entry) >= {"timestamp", "level", "logger", "message", "trace_id", "span_id"}
    assert entry["trace_id"] == format(context.trace_id, "032x")
    assert entry["span_id"] == format(context.span_id, "016x")


def test_export_path_logs_are_not_forwarded_to_otlp(memory_exporters):
    telemetry.init(Flask(__name__))

    logging.getLogger("botocore.endpoint").error("aws sdk error")
    logging.getLogger("urllib3.connectionpool").error("export path error")
    logging.getLogger("volunteer.test").error("application error")
    telemetry._logger_provider.force_flush()

    bodies = [item.log_record.body for item in memory_exporters["logs"].get_finished_logs()]
    assert "application error" in bodies
    assert "aws sdk error" not in bodies
    assert "export path error" not in bodies
    for name in ("urllib3", "requests", "botocore", "opentelemetry"):
        assert logging.getLogger(name).level == logging.WARNING


def test_optional_dynamodb_endpoint_is_used(monkeypatch, memory_exporters):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", ACCESS_KEY)
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", SECRET_KEY)
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    monkeypatch.setenv("AWS_DYNAMODB_TABLE", "solidarytech-volunteers-test")
    monkeypatch.setenv("AWS_ENDPOINT_URL", "http://dynamodb-local:8000")
    sys.modules.pop("app", None)

    with patch("boto3.resource") as resource:
        resource.return_value.Table.return_value = Mock()
        importlib.import_module("app")

    resource.assert_called_once()
    args, kwargs = resource.call_args
    assert args == ("dynamodb",)
    assert kwargs["region_name"] == "us-east-1"
    assert kwargs["endpoint_url"] == "http://dynamodb-local:8000"
    assert kwargs["config"].connect_timeout == 5
    assert kwargs["config"].read_timeout == 10
    assert kwargs["config"].retries["max_attempts"] == 3
    sys.modules.pop("app", None)


@pytest.fixture
def app_module(monkeypatch, memory_exporters, capsys):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", ACCESS_KEY)
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", SECRET_KEY)
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    monkeypatch.setenv("AWS_DYNAMODB_TABLE", "solidarytech-volunteers-test")
    monkeypatch.delenv("AWS_ENDPOINT_URL", raising=False)
    monkeypatch.setenv("OTEL_RESOURCE_ATTRIBUTES", "deployment.environment=test")
    sys.modules.pop("app", None)
    module = importlib.import_module("app")
    module.startup_stdout = capsys.readouterr().out
    # No network access: DynamoDB responses come from the botocore stubber.
    stubber = Stubber(module.table.meta.client)
    stubber.activate()
    module.stubber = stubber
    yield module
    stubber.deactivate()
    sys.modules.pop("app", None)


def test_health_is_not_traced_but_volunteers_is(app_module, memory_exporters):
    app_module.stubber.add_response(
        "scan", {"Items": [], "Count": 0, "ScannedCount": 0}, {"TableName": ANY, "FilterExpression": ANY}
    )
    client = app_module.app.test_client()

    assert client.get("/health").status_code == 200
    assert client.get("/volunteers/1").status_code == 200
    telemetry._tracer_provider.force_flush()

    spans = memory_exporters["spans"].get_finished_spans()
    routes = [span.attributes.get("http.route") for span in spans]
    assert "/volunteers/<int:ngo_id>" in routes
    assert "/health" not in routes
    assert any(span.attributes.get("rpc.service") == "DynamoDB" for span in spans)


def test_aws_credentials_and_payload_are_not_leaked(app_module, memory_exporters):
    app_module.stubber.add_response("put_item", {}, {"TableName": ANY, "Item": ANY})
    client = app_module.app.test_client()

    response = client.post(
        "/volunteers", json={"name": "Ana", "email": VOLUNTEER_EMAIL, "ngo_id": 1}
    )
    assert response.status_code == 201
    created = response.get_json()
    assert created["name"] == "Ana"
    assert created["email"] == VOLUNTEER_EMAIL
    assert created["ngo_id"] == 1
    assert created["volunteer_id"]
    assert created["registered_at"]
    logging.getLogger("volunteer.test").info("after request")
    telemetry._tracer_provider.force_flush()
    telemetry._logger_provider.force_flush()

    # The stdout handler is bound to the setup-phase capture stream, so the
    # startup output is checked here and request-time logs are checked
    # through the OTLP log exporter below (same records, same handler chain).
    stdout = app_module.startup_stdout
    assert "Conectado" in stdout
    for secret in (ACCESS_KEY, SECRET_KEY):
        assert secret not in stdout

    spans = memory_exporters["spans"].get_finished_spans()
    assert spans
    for span in spans:
        serialized = json.dumps(
            {"resource": dict(span.resource.attributes), "attributes": dict(span.attributes)},
            default=str,
        )
        for sensitive in (ACCESS_KEY, SECRET_KEY, VOLUNTEER_EMAIL):
            assert sensitive not in serialized

    logs = memory_exporters["logs"].get_finished_logs()
    assert "after request" in [item.log_record.body for item in logs]
    for item in logs:
        serialized = json.dumps(
            {"body": str(item.log_record.body), "resource": dict(item.log_record.resource.attributes)}
        )
        for secret in (ACCESS_KEY, SECRET_KEY):
            assert secret not in serialized


def test_get_volunteers_returns_dynamodb_items(app_module):
        app_module.stubber.add_response(
            "scan",
            {
                "Items": [
                    {
                        "volunteer_id": {"S": "volunteer-1"},
                        "name": {"S": "Ana"},
                        "email": {"S": VOLUNTEER_EMAIL},
                        "ngo_id": {"N": "1"},
                        "registered_at": {"S": "1700000000"},
                    }
                ],
                "Count": 1,
                "ScannedCount": 1,
            },
            {"TableName": ANY, "FilterExpression": ANY},
        )

        response = app_module.app.test_client().get("/volunteers/1")

        assert response.status_code == 200
        volunteers = response.get_json()
        assert len(volunteers) == 1
        assert volunteers[0]["volunteer_id"] == "volunteer-1"
        assert volunteers[0]["name"] == "Ana"
        assert volunteers[0]["email"] == VOLUNTEER_EMAIL
