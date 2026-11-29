"""OpenTelemetry layer of volunteer-service.

This module is the only place that knows the OpenTelemetry SDK. The rest of
the application calls ``init(app)`` once and ``shutdown()`` at process exit.

Behavior:
- Without ``OTEL_EXPORTER_OTLP_ENDPOINT`` (local development), only the JSON
  stdout logger is configured; no exporter, thread or connection is created.
- With the endpoint defined, traces, metrics and logs are exported over
  OTLP HTTP/Protobuf (port 4318 of the Collector) by background processors,
  so a Collector outage never blocks HTTP requests.

Gunicorn note: ``init`` must run inside each worker, after ``fork()``. This
is guaranteed by ``preload_app = False`` in ``gunicorn.conf.py``.
"""

import datetime
import json
import logging
import os
import socket
import sys
from urllib.parse import unquote

from opentelemetry import trace

log = logging.getLogger(__name__)

SUPPORTED_PROTOCOL = "http/protobuf"
DEFAULT_SERVICE_NAME = "volunteer-service"
HEALTH_EXCLUDED_URLS = r"^.*/health$"

# Loggers used by the export path itself (and by the AWS SDK, which shares
# urllib3). They are raised to WARNING and never forwarded to the OTLP
# handler, so exporting a log cannot produce new logs to export (recursion).
EXPORT_PATH_LOGGERS = ("urllib3", "requests", "botocore", "opentelemetry")

_initialized = False
_shut_down = False
_tracer_provider = None
_meter_provider = None
_logger_provider = None


class JsonFormatter(logging.Formatter):
    """Single-line JSON formatter based only on the standard library."""

    def format(self, record):
        entry = {
            "timestamp": datetime.datetime.fromtimestamp(
                record.created, tz=datetime.timezone.utc
            ).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        span_context = trace.get_current_span().get_span_context()
        if span_context.is_valid:
            entry["trace_id"] = format(span_context.trace_id, "032x")
            entry["span_id"] = format(span_context.span_id, "016x")
        if record.exc_info:
            entry["exception"] = self.formatException(record.exc_info)
        return json.dumps(entry, ensure_ascii=False)


class _ExcludeExportPathFilter(logging.Filter):
    """Drops records emitted by the export path before the OTLP handler."""

    def filter(self, record):
        return not any(
            record.name == name or record.name.startswith(name + ".")
            for name in EXPORT_PATH_LOGGERS
        )


def parse_resource_attributes(raw):
    """Parses ``key1=value1,key2=value2`` (OTEL_RESOURCE_ATTRIBUTES).

    Malformed pairs are ignored; values may be percent-encoded.
    """
    attributes = {}
    for pair in (raw or "").split(","):
        key, separator, value = pair.partition("=")
        key, value = key.strip(), value.strip()
        if not separator or not key:
            continue
        attributes[key] = unquote(value)
    return attributes


def build_resource_attributes():
    """Builds the explicit resource attributes of this process."""
    attributes = parse_resource_attributes(os.getenv("OTEL_RESOURCE_ATTRIBUTES"))
    attributes["service.name"] = (
        os.getenv("OTEL_SERVICE_NAME") or DEFAULT_SERVICE_NAME
    )
    pod_ip = os.getenv("POD_IP")
    if pod_ip:
        attributes["k8s.pod.ip"] = pod_ip
    # One identity per Gunicorn worker: each worker exports its own
    # cumulative metrics, which would collide in Prometheus otherwise.
    attributes["service.instance.id"] = f"{socket.gethostname()}-{os.getpid()}"
    return attributes


def _configure_stdout_logging():
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    if not any(getattr(h, "_service_stdout", False) for h in root.handlers):
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(JsonFormatter())
        handler._service_stdout = True
        root.addHandler(handler)
    for name in EXPORT_PATH_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)


def _create_exporters(endpoint):
    """Creates the OTLP HTTP/Protobuf exporters (replaceable in tests)."""
    from opentelemetry.exporter.otlp.proto.http._log_exporter import (
        OTLPLogExporter,
    )
    from opentelemetry.exporter.otlp.proto.http.metric_exporter import (
        OTLPMetricExporter,
    )
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import (
        OTLPSpanExporter,
    )

    return (
        OTLPSpanExporter(endpoint=f"{endpoint}/v1/traces"),
        OTLPMetricExporter(endpoint=f"{endpoint}/v1/metrics"),
        OTLPLogExporter(endpoint=f"{endpoint}/v1/logs"),
    )


def init(app):
    """Configures logging and, when enabled, OpenTelemetry. Idempotent."""
    global _initialized, _tracer_provider, _meter_provider, _logger_provider

    if _initialized:
        return
    _initialized = True

    _configure_stdout_logging()

    endpoint = (os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT") or "").strip().rstrip("/")
    if not endpoint:
        log.info("OTEL_EXPORTER_OTLP_ENDPOINT ausente; telemetria em modo no-op.")
        return

    protocol = (os.getenv("OTEL_EXPORTER_OTLP_PROTOCOL") or "").strip()
    if protocol and protocol != SUPPORTED_PROTOCOL:
        log.warning(
            "OTEL_EXPORTER_OTLP_PROTOCOL=%s nao suportado; usando %s.",
            protocol,
            SUPPORTED_PROTOCOL,
        )

    from opentelemetry import metrics
    from opentelemetry._logs import set_logger_provider
    from opentelemetry.instrumentation.flask import FlaskInstrumentor
    from opentelemetry.instrumentation.botocore import BotocoreInstrumentor
    from opentelemetry.sdk._logs import LoggerProvider, LoggingHandler
    from opentelemetry.sdk._logs.export import BatchLogRecordProcessor
    from opentelemetry.sdk.metrics import MeterProvider
    from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor

    resource = Resource.create(build_resource_attributes())
    span_exporter, metric_exporter, log_exporter = _create_exporters(endpoint)

    _tracer_provider = TracerProvider(resource=resource)
    _tracer_provider.add_span_processor(BatchSpanProcessor(span_exporter))
    trace.set_tracer_provider(_tracer_provider)

    _meter_provider = MeterProvider(
        resource=resource,
        metric_readers=[PeriodicExportingMetricReader(metric_exporter)],
    )
    metrics.set_meter_provider(_meter_provider)

    _logger_provider = LoggerProvider(resource=resource)
    _logger_provider.add_log_record_processor(BatchLogRecordProcessor(log_exporter))
    set_logger_provider(_logger_provider)

    otlp_handler = LoggingHandler(level=logging.INFO, logger_provider=_logger_provider)
    otlp_handler.addFilter(_ExcludeExportPathFilter())
    logging.getLogger().addHandler(otlp_handler)

    FlaskInstrumentor().instrument_app(
        app,
        excluded_urls=HEALTH_EXCLUDED_URLS,
        tracer_provider=_tracer_provider,
        meter_provider=_meter_provider,
    )
    # Patches botocore clients: must run before the DynamoDB resource is
    # created. Spans carry the AWS operation and table name, never the
    # request payload or credentials.
    BotocoreInstrumentor().instrument(
        tracer_provider=_tracer_provider,
        meter_provider=_meter_provider,
    )

    log.info("Telemetria OpenTelemetry habilitada (OTLP %s).", SUPPORTED_PROTOCOL)


def shutdown():
    """Flushes and stops every provider. Idempotent and failure-isolated."""
    global _shut_down

    if _shut_down:
        return
    _shut_down = True

    for name, provider in (
        ("traces", _tracer_provider),
        ("metrics", _meter_provider),
        ("logs", _logger_provider),
    ):
        if provider is None:
            continue
        try:
            provider.force_flush()
        except Exception:
            log.warning("Falha no flush do provider de %s.", name, exc_info=True)
        try:
            provider.shutdown()
        except Exception:
            log.warning("Falha no shutdown do provider de %s.", name, exc_info=True)
