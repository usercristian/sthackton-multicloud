package telemetry

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync"
	"testing"

	"go.opentelemetry.io/otel"
	"go.opentelemetry.io/otel/attribute"
	"go.opentelemetry.io/otel/trace"
)

// syncBuffer is a goroutine-safe buffer used as the JSON log destination.
type syncBuffer struct {
	mu  sync.Mutex
	buf bytes.Buffer
}

func (b *syncBuffer) Write(p []byte) (int, error) {
	b.mu.Lock()
	defer b.mu.Unlock()
	return b.buf.Write(p)
}

func (b *syncBuffer) String() string {
	b.mu.Lock()
	defer b.mu.Unlock()
	return b.buf.String()
}

// resetState restores the package state between tests.
func resetState(t *testing.T) *syncBuffer {
	t.Helper()
	for _, name := range []string{
		"OTEL_EXPORTER_OTLP_ENDPOINT", "OTEL_EXPORTER_OTLP_PROTOCOL",
		"OTEL_RESOURCE_ATTRIBUTES", "OTEL_SERVICE_NAME", "POD_IP",
	} {
		t.Setenv(name, "")
	}
	out := &syncBuffer{}
	previousDefault := slog.Default()
	mu.Lock()
	shutdown = nil
	stdout = out
	mu.Unlock()
	t.Cleanup(func() {
		mu.Lock()
		shutdown = nil
		mu.Unlock()
		slog.SetDefault(previousDefault)
	})
	return out
}

func jsonLines(t *testing.T, raw string) []map[string]any {
	t.Helper()
	var entries []map[string]any
	for _, line := range strings.Split(strings.TrimSpace(raw), "\n") {
		if line == "" {
			continue
		}
		var entry map[string]any
		if err := json.Unmarshal([]byte(line), &entry); err != nil {
			t.Fatalf("invalid JSON log line %q: %v", line, err)
		}
		entries = append(entries, entry)
	}
	return entries
}

func TestNoopModeWithoutEndpoint(t *testing.T) {
	out := resetState(t)

	shutdownFn, err := Init(context.Background())
	if err != nil {
		t.Fatalf("Init returned error in no-op mode: %v", err)
	}
	if err := shutdownFn(context.Background()); err != nil {
		t.Fatalf("no-op shutdown returned error: %v", err)
	}

	slog.Info("hello")
	found := false
	for _, entry := range jsonLines(t, out.String()) {
		if entry["message"] == "hello" {
			found = true
		}
	}
	if !found {
		t.Fatalf("JSON log not written to stdout: %s", out.String())
	}
	if strings.Contains(out.String(), "habilitada") {
		t.Fatalf("exporters must not be enabled in no-op mode: %s", out.String())
	}
}

func TestParseResourceAttributes(t *testing.T) {
	got := ParseResourceAttributes(" deployment.environment=oci-prod , team=donation%20core,malformed,=empty-key,")
	want := map[string]string{"deployment.environment": "oci-prod", "team": "donation core"}
	if len(got) != len(want) {
		t.Fatalf("got %v, want %v", got, want)
	}
	for key, value := range want {
		if got[key] != value {
			t.Fatalf("got %v, want %v", got, want)
		}
	}
	if len(ParseResourceAttributes("")) != 0 {
		t.Fatal("empty input must produce no attributes")
	}
}

func TestBuildResourceAttributes(t *testing.T) {
	resetState(t)
	t.Setenv("OTEL_RESOURCE_ATTRIBUTES", "deployment.environment=oci-prod")
	t.Setenv("POD_IP", "10.0.0.9")

	attributes := map[attribute.Key]string{}
	for _, kv := range BuildResourceAttributes() {
		attributes[kv.Key] = kv.Value.AsString()
	}

	if attributes["service.name"] != DefaultServiceName {
		t.Fatalf("service.name = %q", attributes["service.name"])
	}
	if attributes["deployment.environment"] != "oci-prod" {
		t.Fatalf("deployment.environment = %q", attributes["deployment.environment"])
	}
	if attributes["k8s.pod.ip"] != "10.0.0.9" {
		t.Fatalf("k8s.pod.ip = %q", attributes["k8s.pod.ip"])
	}
	if attributes["service.instance.id"] == "" {
		t.Fatal("service.instance.id must be set")
	}
}

func TestShutdownIsIdempotentAndIsolatesFailures(t *testing.T) {
	var calls []string
	record := func(name string, fail bool) func(context.Context) error {
		return func(context.Context) error {
			calls = append(calls, name)
			if fail {
				return errors.New(name + " failure")
			}
			return nil
		}
	}
	shutdownFn := newShutdown([]provider{
		{name: "traces", flush: record("traces.flush", true), stop: record("traces.shutdown", true)},
		{name: "metrics", flush: record("metrics.flush", false), stop: record("metrics.shutdown", false)},
		{name: "logs", flush: record("logs.flush", false), stop: record("logs.shutdown", false)},
	})

	first := shutdownFn(context.Background())
	second := shutdownFn(context.Background())

	want := []string{
		"traces.flush", "traces.shutdown",
		"metrics.flush", "metrics.shutdown",
		"logs.flush", "logs.shutdown",
	}
	if strings.Join(calls, ",") != strings.Join(want, ",") {
		t.Fatalf("calls = %v, want %v (second call must not repeat)", calls, want)
	}
	if first == nil || !strings.Contains(first.Error(), "traces flush") {
		t.Fatalf("expected the traces failure to be reported, got %v", first)
	}
	if second != first {
		t.Fatalf("repeated calls must return the first result, got %v and %v", first, second)
	}
}

func TestJSONHandlerExtractsTraceAndSpanID(t *testing.T) {
	var out bytes.Buffer
	logger := slog.New(NewJSONHandler(&out, "donation-service"))

	traceID, _ := trace.TraceIDFromHex("4bf92f3577b34da6a3ce929d0e0e4736")
	spanID, _ := trace.SpanIDFromHex("00f067aa0ba902b7")
	ctx := trace.ContextWithSpanContext(context.Background(), trace.NewSpanContext(trace.SpanContextConfig{
		TraceID:    traceID,
		SpanID:     spanID,
		TraceFlags: trace.FlagsSampled,
	}))

	logger.InfoContext(ctx, "with span")
	logger.InfoContext(context.Background(), "without span")

	entries := jsonLines(t, out.String())
	if len(entries) != 2 {
		t.Fatalf("expected 2 log lines, got %d: %s", len(entries), out.String())
	}
	withSpan, withoutSpan := entries[0], entries[1]
	for _, key := range []string{"timestamp", "level", "logger", "message", "trace_id", "span_id"} {
		if _, ok := withSpan[key]; !ok {
			t.Fatalf("missing %q in %v", key, withSpan)
		}
	}
	if withSpan["trace_id"] != traceID.String() || withSpan["span_id"] != spanID.String() {
		t.Fatalf("wrong trace context: %v", withSpan)
	}
	if _, ok := withoutSpan["trace_id"]; ok {
		t.Fatalf("trace_id must be absent without span: %v", withoutSpan)
	}
}

func TestInitExportsOverOTLPHTTP(t *testing.T) {
	out := resetState(t)

	var mu sync.Mutex
	paths := map[string]string{}
	collector := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		mu.Lock()
		paths[r.URL.Path] = r.Header.Get("Content-Type")
		mu.Unlock()
		w.WriteHeader(http.StatusOK)
	}))
	defer collector.Close()

	t.Setenv("OTEL_EXPORTER_OTLP_ENDPOINT", collector.URL+"/")
	t.Setenv("OTEL_EXPORTER_OTLP_PROTOCOL", "grpc")

	ctx := context.Background()
	shutdownFn, err := Init(ctx)
	if err != nil {
		t.Fatalf("Init: %v", err)
	}
	again, _ := Init(ctx)
	if again == nil {
		t.Fatal("second Init must return the existing shutdown function")
	}

	_, span := otel.Tracer("test").Start(ctx, "operation")
	slog.InfoContext(trace.ContextWithSpan(ctx, span), "exported log")
	span.End()
	counter, _ := otel.Meter("test").Int64Counter("test_counter")
	counter.Add(ctx, 1)

	if err := shutdownFn(ctx); err != nil {
		t.Fatalf("shutdown: %v", err)
	}
	if err := again(ctx); err != nil {
		t.Fatalf("second shutdown: %v", err)
	}

	mu.Lock()
	defer mu.Unlock()
	for _, path := range []string{"/v1/traces", "/v1/metrics", "/v1/logs"} {
		if contentType, ok := paths[path]; !ok || contentType != "application/x-protobuf" {
			t.Fatalf("expected protobuf POST to %s, got %v", path, paths)
		}
	}
	if !strings.Contains(out.String(), "nao suportado") {
		t.Fatalf("expected protocol warning in stdout: %s", out.String())
	}
}
