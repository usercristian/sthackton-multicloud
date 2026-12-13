package main

import (
	"context"
	"database/sql"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"net/http"
	"os"
	"os/signal"
	"strings"
	"syscall"
	"time"

	"donation-service/telemetry"

	"github.com/aws/aws-sdk-go/aws"
	"github.com/aws/aws-sdk-go/aws/session"
	"github.com/aws/aws-sdk-go/service/sqs"
	_ "github.com/jackc/pgx/v4/stdlib"
	"github.com/joho/godotenv"
	"go.opentelemetry.io/contrib/instrumentation/net/http/otelhttp"
	"go.opentelemetry.io/otel/trace"
)

const (
	shutdownTimeout      = 10 * time.Second
	dbPingTimeout        = 5 * time.Second
	dbQueryTimeout       = 10 * time.Second
	dbStartupMaxAttempts = 5
	dbStartupBaseBackoff = 2 * time.Second
)

func classifyDatabaseFailure(err error) string {
	var stateErr interface{ SQLState() string }
	if errors.As(err, &stateErr) {
		switch state := stateErr.SQLState(); {
		case state == "28P01" || state == "28000":
			return "authentication_failed"
		case state == "25006":
			return "read_only_transaction"
		case strings.HasPrefix(state, "08"):
			return "connection_failure"
		}
	}

	message := strings.ToLower(err.Error())
	switch {
	case strings.Contains(message, "read-only transaction"),
		strings.Contains(message, "read only transaction"):
		return "read_only_transaction"
	case strings.Contains(message, "password authentication failed"),
		strings.Contains(message, "scram"),
		strings.Contains(message, "authentication failed"):
		return "authentication_failed"
	case strings.Contains(message, "no encryption"),
		strings.Contains(message, "ssl"),
		strings.Contains(message, "tls"):
		return "ssl_tls_failure"
	case strings.Contains(message, "timeout"),
		strings.Contains(message, "timed out"),
		errors.Is(err, context.DeadlineExceeded):
		return "network_timeout"
	case strings.Contains(message, "no pg_hba.conf entry"):
		return "pg_hba_rejected"
	default:
		return "database_connection_error"
	}
}

func logDatabaseFailure(ctx context.Context, level slog.Level, message string, err error) {
	slog.Log(ctx, level, message,
		"error_class", fmt.Sprintf("%T", err),
		"reason", classifyDatabaseFailure(err),
	)
}

func pingWithRetry(ctx context.Context, ping func(context.Context) error, maxAttempts int, baseDelay time.Duration) error {
	var lastErr error
	delay := baseDelay
	for attempt := 1; attempt <= maxAttempts; attempt++ {
		pingCtx, cancel := context.WithTimeout(ctx, dbPingTimeout)
		lastErr = ping(pingCtx)
		cancel()
		if lastErr == nil {
			return nil
		}
		if attempt == maxAttempts {
			logDatabaseFailure(ctx, slog.LevelError, "Falha final ao conectar ao PostgreSQL.", lastErr)
			break
		}
		logDatabaseFailure(ctx, slog.LevelWarn, "Falha ao conectar ao PostgreSQL; tentando novamente.", lastErr)
		slog.Warn("Nova tentativa de conexão com PostgreSQL.",
			"attempt", attempt, "max_attempts", maxAttempts, "backoff_seconds", int(delay.Seconds()))
		timer := time.NewTimer(delay)
		select {
		case <-ctx.Done():
			timer.Stop()
			return ctx.Err()
		case <-timer.C:
		}
		delay *= 2
	}
	return lastErr
}

type Donation struct {
	ID        int       `json:"id"`
	NgoID     int       `json:"ngo_id"`
	Amount    float64   `json:"amount"`
	DonorName string    `json:"donor_name"`
	Status    string    `json:"status"`
	CreatedAt time.Time `json:"created_at"`
}

type App struct {
	DB          *sql.DB
	SqsSvc      *sqs.SQS
	SqsQueueURL string
}

func main() {
	os.Exit(serve())
}

// serve returns the process exit code. It exists so that the deferred
// telemetry shutdown runs before os.Exit, which skips deferred calls.
func serve() int {
	_ = godotenv.Load()

	ctx, stop := signal.NotifyContext(context.Background(), syscall.SIGINT, syscall.SIGTERM)
	defer stop()

	shutdownTelemetry, err := telemetry.Init(ctx)
	if err != nil {
		slog.Warn("Telemetria desabilitada por erro de inicializacao.", "error", err)
	}
	defer func() {
		shutdownCtx, cancel := context.WithTimeout(context.Background(), shutdownTimeout)
		defer cancel()
		if err := shutdownTelemetry(shutdownCtx); err != nil {
			slog.Warn("Falha ao encerrar a telemetria.", "error", err)
		}
	}()

	if err := run(ctx); err != nil {
		slog.Error("donation-service encerrado com erro.", "error", err)
		return 1
	}
	return 0
}

// run starts the service and blocks until the context is cancelled or the
// server fails. Errors never include DATABASE_URL or AWS credentials.
func run(ctx context.Context) error {
	port := os.Getenv("PORT")
	if port == "" {
		port = "8082"
	}

	dbURL := os.Getenv("DATABASE_URL")
	if dbURL == "" {
		return errors.New("DATABASE_URL é obrigatória")
	}

	db, err := sql.Open("pgx", dbURL)
	if err != nil {
		return errors.New("erro ao abrir conexão com o banco de dados")
	}
	db.SetMaxOpenConns(10)
	db.SetMaxIdleConns(5)
	db.SetConnMaxLifetime(5 * time.Minute)
	if err = pingWithRetry(ctx, db.PingContext, dbStartupMaxAttempts, dbStartupBaseBackoff); err != nil {
		_ = db.Close()
		return errors.New("erro ao conectar ao banco de dados")
	}
	defer db.Close()
	slog.Info("Conectado ao PostgreSQL (donation-service).")

	var sqsSvc *sqs.SQS
	queueURL := os.Getenv("AWS_SQS_URL")
	region := os.Getenv("AWS_REGION")
	if queueURL != "" && region != "" {
		sess, _ := session.NewSession(&aws.Config{Region: aws.String(region)})
		sqsSvc = sqs.New(sess)
		slog.Info("Integração com AWS SQS ativada.")
	}

	app := &App{DB: db, SqsSvc: sqsSvc, SqsQueueURL: queueURL}

	server := &http.Server{
		Addr:              ":" + port,
		Handler:           newHandler(app),
		ReadHeaderTimeout: 10 * time.Second,
		WriteTimeout:      30 * time.Second,
		IdleTimeout:       60 * time.Second,
	}

	serverErr := make(chan error, 1)
	go func() {
		slog.Info("donation-service rodando.", "port", port)
		serverErr <- server.ListenAndServe()
	}()

	select {
	case err := <-serverErr:
		if errors.Is(err, http.ErrServerClosed) {
			return nil
		}
		return err
	case <-ctx.Done():
		slog.Info("Sinal de encerramento recebido; finalizando requisicoes.")
		shutdownCtx, cancel := context.WithTimeout(context.Background(), shutdownTimeout)
		defer cancel()
		return server.Shutdown(shutdownCtx)
	}
}

// newHandler wraps the routes with otelhttp. /health is filtered so probes do
// not generate spans; every other route does.
func newHandler(app *App) http.Handler {
	mux := http.NewServeMux()
	mux.HandleFunc("/health", app.HealthHandler)
	mux.HandleFunc("/donations", app.DonationHandler)

	return otelhttp.NewHandler(mux, "donation-service",
		otelhttp.WithFilter(func(r *http.Request) bool {
			return r.URL.Path != "/health"
		}),
		otelhttp.WithSpanNameFormatter(func(_ string, r *http.Request) string {
			return r.Method + " " + r.URL.Path
		}),
	)
}

func (a *App) HealthHandler(w http.ResponseWriter, r *http.Request) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(http.StatusOK)
	if _, err := w.Write([]byte(`{"status":"ok","service":"donation-service"}`)); err != nil {
		slog.ErrorContext(r.Context(), "Erro ao escrever resposta de health check.", "error", err)
	}
}

func (a *App) DonationHandler(w http.ResponseWriter, r *http.Request) {
	ctx := r.Context()
	w.Header().Set("Content-Type", "application/json")

	if r.Method == http.MethodPost {
		var d Donation
		if err := json.NewDecoder(r.Body).Decode(&d); err != nil {
			http.Error(w, `{"error":"Payload inválido"}`, http.StatusBadRequest)
			return
		}

		d.Status = "APPROVED" // Simulação de gateway de pagamento
		queryCtx, cancel := context.WithTimeout(ctx, dbQueryTimeout)
		defer cancel()
		err := a.DB.QueryRowContext(queryCtx,
			"INSERT INTO donations (ngo_id, amount, donor_name, status) VALUES ($1, $2, $3, $4) RETURNING id, created_at",
			d.NgoID, d.Amount, d.DonorName, d.Status,
		).Scan(&d.ID, &d.CreatedAt)

		if err != nil {
			logDatabaseFailure(ctx, slog.LevelError, "Erro ao salvar doação.", err)
			http.Error(w, `{"error":"Erro interno"}`, http.StatusInternalServerError)
			return
		}

		slog.InfoContext(ctx, "Doação registrada no PostgreSQL.", "donation_id", d.ID, "ngo_id", d.NgoID)

		if a.SqsSvc != nil {
			// The request context is cancelled when the handler returns; the
			// goroutine keeps only the span context so its logs stay
			// correlated with the request trace.
			eventCtx := trace.ContextWithSpanContext(context.Background(), trace.SpanContextFromContext(ctx))
			go a.sendNotificationEvent(eventCtx, d)
		}

		w.WriteHeader(http.StatusCreated)
		if err := json.NewEncoder(w).Encode(d); err != nil {
			slog.ErrorContext(ctx, "Erro ao codificar resposta da doação.", "error", err)
		}
		return
	}

	if r.Method == http.MethodGet {
		queryCtx, cancel := context.WithTimeout(ctx, dbQueryTimeout)
		defer cancel()
		rows, err := a.DB.QueryContext(queryCtx, "SELECT id, ngo_id, amount, donor_name, status, created_at FROM donations ORDER BY id DESC")
		if err != nil {
			logDatabaseFailure(ctx, slog.LevelError, "Erro ao consultar doações.", err)
			http.Error(w, `{"error":"Erro interno"}`, http.StatusInternalServerError)
			return
		}
		defer rows.Close()

		donations := []Donation{}
		for rows.Next() {
			var d Donation
			if err := rows.Scan(&d.ID, &d.NgoID, &d.Amount, &d.DonorName, &d.Status, &d.CreatedAt); err != nil {
				logDatabaseFailure(ctx, slog.LevelError, "Erro ao ler doação.", err)
				http.Error(w, `{"error":"Erro interno"}`, http.StatusInternalServerError)
				return
			}
			donations = append(donations, d)
		}

		if err := rows.Err(); err != nil {
			logDatabaseFailure(ctx, slog.LevelError, "Erro ao percorrer doações.", err)
			http.Error(w, `{"error":"Erro interno"}`, http.StatusInternalServerError)
			return
		}

		if err := json.NewEncoder(w).Encode(donations); err != nil {
			slog.ErrorContext(ctx, "Erro ao codificar resposta das doações.", "error", err)
		}
		return
	}

	http.Error(w, `{"error":"Método não permitido"}`, http.StatusMethodNotAllowed)
}

func (a *App) sendNotificationEvent(ctx context.Context, d Donation) {
	body, _ := json.Marshal(d)
	_, err := a.SqsSvc.SendMessage(&sqs.SendMessageInput{
		MessageBody: aws.String(string(body)),
		QueueUrl:    aws.String(a.SqsQueueURL),
	})
	if err != nil {
		slog.ErrorContext(ctx, "Falha ao despachar evento SQS.", "error", err, "donation_id", d.ID)
		return
	}
	slog.InfoContext(ctx, "Evento de doação publicado no SQS.", "donation_id", d.ID)
}
