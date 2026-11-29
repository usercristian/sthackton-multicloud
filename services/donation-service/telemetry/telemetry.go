// Package telemetry is the OpenTelemetry layer of donation-service.
//
// It is the only package that knows the OpenTelemetry SDK. main calls Init
// once at startup and the returned shutdown function during graceful
// shutdown.
//
// Without OTEL_EXPORTER_OTLP_ENDPOINT (local development) only the JSON
// stdout logger is configured and no exporter is created (no-op mode). With
// the endpoint defined, traces, metrics and logs are exported over OTLP
// HTTP/Protobuf (port 4318 of the Collector) by background processors, so a
// Collector outage never blocks HTTP requests.
package telemetry

import (
	"context"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"net/url"
	"os"
	"strings"
	"sync"
	"time"

	"go.opentelemetry.io/contrib/bridges/otelslog"
	"go.opentelemetry.io/otel"
	"go.opentelemetry.io/otel/attribute"
	"go.opentelemetry.io/otel/exporters/otlp/otlplog/otlploghttp"
	"go.opentelemetry.io/otel/exporters/otlp/otlpmetric/otlpmetrichttp"
	"go.opentelemetry.io/otel/exporters/otlp/otlptrace/otlptracehttp"
	"go.opentelemetry.io/otel/propagation"
	sdklog "go.opentelemetry.io/otel/sdk/log"
	sdkmetric "go.opentelemetry.io/otel/sdk/metric"
	"go.opentelemetry.io/otel/sdk/resource"
	sdktrace "go.opentelemetry.io/otel/sdk/trace"
)

const (
	// SupportedProtocol is the only OTLP protocol used by this service.
	SupportedProtocol = "http/protobuf"
	// DefaultServiceName is used when OTEL_SERVICE_NAME is not defined.
	DefaultServiceName = "donation-service"

	instrumentationName = "donation-service"
	providerTimeout     = 5 * time.Second
)

// ShutdownFunc flushes and stops the telemetry providers.
type ShutdownFunc func(context.Context) error

var (
	mu       sync.Mutex
	shutdown ShutdownFunc
	// stdout is the destination of JSON logs (replaceable in tests).
	stdout io.Writer = os.Stdout
)

// Init configures structured logging and, when OTEL_EXPORTER_OTLP_ENDPOINT
// is defined, the OpenTelemetry providers. It is idempotent: later calls
// return the shutdown function of the first call. On error the service keeps
// running in no-op mode and the returned shutdown function is still safe.
func Init(ctx context.Context) (ShutdownFunc, error) {
	mu.Lock()
	defer mu.Unlock()

	if shutdown != nil {
		return shutdown, nil
	}

	stdoutHandler := NewJSONHandler(stdout, instrumentationName)
	slog.SetDefault(slog.New(stdoutHandler))

	// Errors of the export path are written only to stdout. Since
	// slog.SetDefault also redirects the standard log package, sending them
	// to the default logger would route them to the OTLP log exporter, and a
	// failed export would produce new logs to export (recursion).
	exportPathLogger := slog.New(NewJSONHandler(stdout, "opentelemetry"))
	otel.SetErrorHandler(otel.ErrorHandlerFunc(func(err error) {
		exportPathLogger.Warn("OpenTelemetry export error", "error", err)
	}))

	endpoint := strings.TrimRight(strings.TrimSpace(os.Getenv("OTEL_EXPORTER_OTLP_ENDPOINT")), "/")
	if endpoint == "" {
		slog.Info("OTEL_EXPORTER_OTLP_ENDPOINT ausente; telemetria em modo no-op.")
		shutdown = noopShutdown
		return shutdown, nil
	}

	if protocol := strings.TrimSpace(os.Getenv("OTEL_EXPORTER_OTLP_PROTOCOL")); protocol != "" && protocol != SupportedProtocol {
		slog.Warn("OTEL_EXPORTER_OTLP_PROTOCOL nao suportado; usando http/protobuf.", "protocol", protocol)
	}

	res, err := resource.Merge(resource.Default(), resource.NewSchemaless(BuildResourceAttributes()...))
	if err != nil {
		shutdown = noopShutdown
		return shutdown, fmt.Errorf("telemetry resource: %w", err)
	}

	spanExporter, err := otlptracehttp.New(ctx, otlptracehttp.WithEndpointURL(endpoint+"/v1/traces"))
	if err != nil {
		shutdown = noopShutdown
		return shutdown, fmt.Errorf("telemetry span exporter: %w", err)
	}
	metricExporter, err := otlpmetrichttp.New(ctx, otlpmetrichttp.WithEndpointURL(endpoint+"/v1/metrics"))
	if err != nil {
		shutdown = noopShutdown
		return shutdown, errors.Join(fmt.Errorf("telemetry metric exporter: %w", err), spanExporter.Shutdown(ctx))
	}
	logExporter, err := otlploghttp.New(ctx, otlploghttp.WithEndpointURL(endpoint+"/v1/logs"))
	if err != nil {
		shutdown = noopShutdown
		return shutdown, errors.Join(
			fmt.Errorf("telemetry log exporter: %w", err),
			spanExporter.Shutdown(ctx),
			metricExporter.Shutdown(ctx),
		)
	}

	tracerProvider := sdktrace.NewTracerProvider(
		sdktrace.WithResource(res),
		sdktrace.WithBatcher(spanExporter),
	)
	meterProvider := sdkmetric.NewMeterProvider(
		sdkmetric.WithResource(res),
		sdkmetric.WithReader(sdkmetric.NewPeriodicReader(metricExporter)),
	)
	loggerProvider := sdklog.NewLoggerProvider(
		sdklog.WithResource(res),
		sdklog.WithProcessor(sdklog.NewBatchProcessor(logExporter)),
	)

	otel.SetTracerProvider(tracerProvider)
	otel.SetMeterProvider(meterProvider)
	otel.SetTextMapPropagator(propagation.NewCompositeTextMapPropagator(
		propagation.TraceContext{},
		propagation.Baggage{},
	))

	otlpHandler := otelslog.NewHandler(instrumentationName, otelslog.WithLoggerProvider(loggerProvider))
	slog.SetDefault(slog.New(fanoutHandler{handlers: []slog.Handler{stdoutHandler, otlpHandler}}))

	shutdown = newShutdown([]provider{
		{name: "traces", flush: tracerProvider.ForceFlush, stop: tracerProvider.Shutdown},
		{name: "metrics", flush: meterProvider.ForceFlush, stop: meterProvider.Shutdown},
		{name: "logs", flush: loggerProvider.ForceFlush, stop: loggerProvider.Shutdown},
	})

	slog.Info("Telemetria OpenTelemetry habilitada (OTLP http/protobuf).")
	return shutdown, nil
}

// ParseResourceAttributes parses "key1=value1,key2=value2"
// (OTEL_RESOURCE_ATTRIBUTES). Malformed pairs are ignored and values may be
// percent-encoded.
func ParseResourceAttributes(raw string) map[string]string {
	attributes := map[string]string{}
	for _, pair := range strings.Split(raw, ",") {
		key, value, found := strings.Cut(pair, "=")
		key, value = strings.TrimSpace(key), strings.TrimSpace(value)
		if !found || key == "" {
			continue
		}
		if decoded, err := url.PathUnescape(value); err == nil {
			value = decoded
		}
		attributes[key] = value
	}
	return attributes
}

// BuildResourceAttributes returns the explicit resource attributes of this
// process: OTEL_RESOURCE_ATTRIBUTES merged with service.name, k8s.pod.ip and
// service.instance.id.
func BuildResourceAttributes() []attribute.KeyValue {
	attributes := ParseResourceAttributes(os.Getenv("OTEL_RESOURCE_ATTRIBUTES"))

	serviceName := os.Getenv("OTEL_SERVICE_NAME")
	if serviceName == "" {
		serviceName = DefaultServiceName
	}
	attributes["service.name"] = serviceName

	if podIP := os.Getenv("POD_IP"); podIP != "" {
		attributes["k8s.pod.ip"] = podIP
	}

	hostname, err := os.Hostname()
	if err != nil || hostname == "" {
		hostname = "unknown"
	}
	attributes["service.instance.id"] = fmt.Sprintf("%s-%d", hostname, os.Getpid())

	keyValues := make([]attribute.KeyValue, 0, len(attributes))
	for key, value := range attributes {
		keyValues = append(keyValues, attribute.String(key, value))
	}
	return keyValues
}

type provider struct {
	name  string
	flush func(context.Context) error
	stop  func(context.Context) error
}

// newShutdown returns an idempotent shutdown function. Each provider is
// flushed and stopped independently, with its own timeout, so a failure or
// a slow provider does not prevent the others from flushing.
func newShutdown(providers []provider) ShutdownFunc {
	var once sync.Once
	var result error
	return func(ctx context.Context) error {
		once.Do(func() {
			var errs []error
			for _, p := range providers {
				if err := callWithTimeout(ctx, p.flush); err != nil {
					errs = append(errs, fmt.Errorf("%s flush: %w", p.name, err))
				}
				if err := callWithTimeout(ctx, p.stop); err != nil {
					errs = append(errs, fmt.Errorf("%s shutdown: %w", p.name, err))
				}
			}
			result = errors.Join(errs...)
		})
		return result
	}
}

func callWithTimeout(ctx context.Context, call func(context.Context) error) error {
	ctx, cancel := context.WithTimeout(ctx, providerTimeout)
	defer cancel()
	return call(ctx)
}

func noopShutdown(context.Context) error { return nil }
