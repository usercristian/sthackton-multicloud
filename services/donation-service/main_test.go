package main

import (
	"bytes"
	"context"
	"database/sql"
	"database/sql/driver"
	"encoding/json"
	"errors"
	"io"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync"
	"testing"
	"time"

	"go.opentelemetry.io/otel"
	sdktrace "go.opentelemetry.io/otel/sdk/trace"
	"go.opentelemetry.io/otel/sdk/trace/tracetest"
)

func TestHealthIsNotTracedButDonationsIs(t *testing.T) {
	recorder := tracetest.NewSpanRecorder()
	previous := otel.GetTracerProvider()
	otel.SetTracerProvider(sdktrace.NewTracerProvider(sdktrace.WithSpanProcessor(recorder)))
	t.Cleanup(func() { otel.SetTracerProvider(previous) })

	// A nil DB is enough: /health does not touch it and an unsupported
	// method on /donations returns 405 before any query.
	handler := newHandler(&App{})

	for _, req := range []*http.Request{
		httptest.NewRequest(http.MethodGet, "/health", nil),
		httptest.NewRequest(http.MethodPut, "/donations", nil),
	} {
		handler.ServeHTTP(httptest.NewRecorder(), req)
	}

	spans := recorder.Ended()
	if len(spans) != 1 {
		t.Fatalf("expected exactly one span, got %d", len(spans))
	}
	if name := spans[0].Name(); name != "PUT /donations" {
		t.Fatalf("unexpected span name %q", name)
	}
}

type unitTestDonationStore struct {
	mu        sync.Mutex
	nextID    int64
	donations []Donation
}

func (s *unitTestDonationStore) insert(args []driver.NamedValue) (driver.Rows, error) {
	if len(args) != 4 {
		return nil, errors.New("unexpected donation insert arguments")
	}
	ngoID, ok := args[0].Value.(int64)
	if !ok {
		return nil, errors.New("ngo_id is not an integer")
	}
	amount, ok := args[1].Value.(float64)
	if !ok {
		return nil, errors.New("amount is not a float")
	}
	donorName, ok := args[2].Value.(string)
	if !ok {
		return nil, errors.New("donor_name is not a string")
	}
	status, ok := args[3].Value.(string)
	if !ok {
		return nil, errors.New("status is not a string")
	}

	s.mu.Lock()
	defer s.mu.Unlock()
	s.nextID++
	createdAt := time.Date(2026, time.January, 1, 12, 0, 0, 0, time.UTC)
	donation := Donation{
		ID:        int(s.nextID),
		NgoID:     int(ngoID),
		Amount:    amount,
		DonorName: donorName,
		Status:    status,
		CreatedAt: createdAt,
	}
	s.donations = append(s.donations, donation)
	return &unitTestRows{
		columns: []string{"id", "created_at"},
		values:  [][]driver.Value{{s.nextID, createdAt}},
	}, nil
}

func (s *unitTestDonationStore) list() driver.Rows {
	s.mu.Lock()
	defer s.mu.Unlock()

	values := make([][]driver.Value, 0, len(s.donations))
	for index := len(s.donations) - 1; index >= 0; index-- {
		donation := s.donations[index]
		values = append(values, []driver.Value{
			int64(donation.ID),
			int64(donation.NgoID),
			donation.Amount,
			donation.DonorName,
			donation.Status,
			donation.CreatedAt,
		})
	}
	return &unitTestRows{
		columns: []string{"id", "ngo_id", "amount", "donor_name", "status", "created_at"},
		values:  values,
	}
}

type unitTestConnector struct {
	store *unitTestDonationStore
}

func (c unitTestConnector) Connect(context.Context) (driver.Conn, error) {
	return unitTestConnection(c), nil
}

func (c unitTestConnector) Driver() driver.Driver {
	return unitTestDriver(c)
}

type unitTestDriver struct {
	store *unitTestDonationStore
}

func (d unitTestDriver) Open(string) (driver.Conn, error) {
	return unitTestConnection(d), nil
}

type unitTestConnection struct {
	store *unitTestDonationStore
}

func (unitTestConnection) Prepare(string) (driver.Stmt, error) {
	return nil, errors.New("unexpected prepared statement")
}

func (unitTestConnection) Close() error {
	return nil
}

func (unitTestConnection) Begin() (driver.Tx, error) {
	return nil, errors.New("unexpected transaction")
}

func (c unitTestConnection) QueryContext(
	_ context.Context,
	query string,
	args []driver.NamedValue,
) (driver.Rows, error) {
	switch {
	case strings.HasPrefix(query, "INSERT INTO donations"):
		return c.store.insert(args)
	case strings.HasPrefix(query, "SELECT id, ngo_id, amount, donor_name, status, created_at"):
		return c.store.list(), nil
	default:
		return nil, errors.New("unexpected query")
	}
}

type unitTestRows struct {
	columns []string
	values  [][]driver.Value
	index   int
}

func (r *unitTestRows) Columns() []string {
	return r.columns
}

func (r *unitTestRows) Close() error {
	return nil
}

func (r *unitTestRows) Next(destination []driver.Value) error {
	if r.index >= len(r.values) {
		return io.EOF
	}
	copy(destination, r.values[r.index])
	r.index++
	return nil
}

func newUnitTestHandler(t *testing.T) http.Handler {
	t.Helper()
	db := sql.OpenDB(unitTestConnector{store: &unitTestDonationStore{}})
	t.Cleanup(func() {
		if err := db.Close(); err != nil {
			t.Errorf("close test database: %v", err)
		}
	})
	return newHandler(&App{DB: db})
}

func TestHealthHandler(t *testing.T) {
	recorder := httptest.NewRecorder()
	newUnitTestHandler(t).ServeHTTP(recorder, httptest.NewRequest(http.MethodGet, "/health", nil))

	if recorder.Code != http.StatusOK {
		t.Fatalf("expected status %d, got %d", http.StatusOK, recorder.Code)
	}
	var response map[string]string
	if err := json.Unmarshal(recorder.Body.Bytes(), &response); err != nil {
		t.Fatalf("decode health response: %v", err)
	}
	if response["status"] != "ok" || response["service"] != "donation-service" {
		t.Fatalf("unexpected health response: %#v", response)
	}
}

func TestCreateAndListDonations(t *testing.T) {
	handler := newUnitTestHandler(t)
	payload := `{"ngo_id":7,"amount":12.5,"donor_name":"Local Donor"}`
	createRecorder := httptest.NewRecorder()
	handler.ServeHTTP(
		createRecorder,
		httptest.NewRequest(http.MethodPost, "/donations", strings.NewReader(payload)),
	)

	if createRecorder.Code != http.StatusCreated {
		t.Fatalf("expected status %d, got %d: %s", http.StatusCreated, createRecorder.Code, createRecorder.Body.String())
	}
	var created Donation
	if err := json.Unmarshal(createRecorder.Body.Bytes(), &created); err != nil {
		t.Fatalf("decode created donation: %v", err)
	}
	if created.ID != 1 || created.NgoID != 7 || created.Amount != 12.5 ||
		created.DonorName != "Local Donor" || created.Status != "APPROVED" {
		t.Fatalf("unexpected created donation: %#v", created)
	}

	listRecorder := httptest.NewRecorder()
	handler.ServeHTTP(listRecorder, httptest.NewRequest(http.MethodGet, "/donations", nil))
	if listRecorder.Code != http.StatusOK {
		t.Fatalf("expected status %d, got %d", http.StatusOK, listRecorder.Code)
	}
	var donations []Donation
	if err := json.Unmarshal(listRecorder.Body.Bytes(), &donations); err != nil {
		t.Fatalf("decode donations: %v", err)
	}
	if len(donations) != 1 || donations[0] != created {
		t.Fatalf("unexpected donation list: %#v", donations)
	}
}

func TestPingWithRetrySucceedsAfterTransientFailures(t *testing.T) {
	attempts := 0
	err := pingWithRetry(context.Background(), func(ctx context.Context) error {
		if _, ok := ctx.Deadline(); !ok {
			t.Fatal("expected ping context to carry a timeout deadline")
		}
		attempts++
		if attempts < 3 {
			return errors.New("database warming up")
		}
		return nil
	}, 5, time.Millisecond)
	if err != nil {
		t.Fatalf("expected retry to succeed, got: %v", err)
	}
	if attempts != 3 {
		t.Fatalf("expected 3 attempts, got %d", attempts)
	}
}

func TestClassifyDatabaseFailure(t *testing.T) {
	tests := []struct {
		message string
		reason  string
	}{
		{message: "SCRAM authentication failed", reason: "authentication_failed"},
		{message: "connection timed out", reason: "network_timeout"},
		{message: "server requires SSL", reason: "ssl_tls_failure"},
		{message: "cannot execute UPDATE in a read-only transaction", reason: "read_only_transaction"},
	}

	for _, test := range tests {
		t.Run(test.reason, func(t *testing.T) {
			err := errors.New(test.message)
			if got := classifyDatabaseFailure(err); got != test.reason {
				t.Fatalf("classifyDatabaseFailure() = %q, want %q", got, test.reason)
			}
		})
	}
}

func TestLogDatabaseFailureDoesNotExposeErrorMessage(t *testing.T) {
	const secret = "db-password-must-not-be-logged"
	var output bytes.Buffer
	previous := slog.Default()
	slog.SetDefault(slog.New(slog.NewTextHandler(&output, nil)))
	t.Cleanup(func() { slog.SetDefault(previous) })

	logDatabaseFailure(
		context.Background(),
		slog.LevelError,
		"Falha ao conectar ao PostgreSQL.",
		errors.New("SCRAM authentication failed for password="+secret),
	)

	logOutput := output.String()
	if strings.Contains(logOutput, secret) {
		t.Fatal("database error log exposed the secret")
	}
	if !strings.Contains(logOutput, "authentication_failed") {
		t.Fatalf("database error log omitted its sanitized reason: %s", logOutput)
	}
	if !strings.Contains(logOutput, "*errors.errorString") {
		t.Fatalf("database error log omitted its class: %s", logOutput)
	}
}
