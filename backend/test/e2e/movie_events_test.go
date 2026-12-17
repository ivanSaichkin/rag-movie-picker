//go:build e2e && browser

package e2e_test

import (
	"net/http"
	"os"
	"os/exec"
	"testing"

	"github.com/jackc/pgx/v5"

	"github.com/ivanSaichkin/rag-movie-picker/backend/internal/infrastructure/persistence/postgres"
)

func TestMovieEventsBrowser(t *testing.T) {
	address := freeAddress(t)
	url, dsn := startBackend(t, address, "http://"+address)
	ctx := t.Context()
	cmd := exec.CommandContext(ctx, "node", "movie_events.cjs", url)
	if output, err := cmd.CombinedOutput(); err != nil {
		t.Fatalf("browser: %v\n%s", err, output)
	}
	conn, err := pgx.Connect(ctx, dsn)
	if err != nil {
		t.Fatal(err)
	}
	defer func() {
		if err := conn.Close(ctx); err != nil {
			t.Error(err)
		}
	}()
	check := func() {
		t.Helper()
		var total, owned, first, second, unknown int
		err := conn.QueryRow(ctx, `SELECT count(*),
 count(*) FILTER (WHERE u.email='owner@example.org' AND e.action='card_open' AND e.movie_id=603 AND e.occurred_at<=now()),
 count(*) FILTER (WHERE h.query='космос'),count(*) FILTER (WHERE h.query='фантастика'),
 count(*) FILTER (WHERE e.recommendation_id IS NULL)
 FROM movie_card_opens e JOIN users u ON u.id=e.user_id
 LEFT JOIN search_history h ON h.user_id=e.user_id AND h.response->>'recommendation_id'=e.recommendation_id::text`).Scan(&total, &owned, &first, &second, &unknown)
		if err != nil || total != 5 || owned != 5 || first != 2 || second != 1 || unknown != 2 {
			t.Fatalf("events total=%d owned=%d first=%d second=%d unknown=%d: %v", total, owned, first, second, unknown, err)
		}
		var actions string
		var sourced int
		err = conn.QueryRow(ctx, `SELECT string_agg(action,',' ORDER BY occurred_at,action_index),count(recommendation_id)
 FROM movie_activity WHERE action <> 'card_open'`).Scan(&actions, &sourced)
		if err != nil || actions != "add,remove,add,watched,like,change_rating,clear_rating,dislike,remove" || sourced != 4 {
			t.Fatalf("actions=%s sourced=%d: %v", actions, sourced, err)
		}
		var deletes int
		err = conn.QueryRow(ctx, "SELECT count(*) FROM movie_events WHERE operation='delete'").Scan(&deletes)
		if err != nil || deletes != 2 {
			t.Fatalf("delete events including retries = %d, want 2: %v", deletes, err)
		}
	}
	check()
	latest, err := postgres.LatestVersion()
	if err != nil {
		t.Fatal(err)
	}
	if err := postgres.Down(dsn, int(latest)-3); err != nil {
		t.Fatal(err)
	}
	testPreviousAPI(t, dsn)
	if err := postgres.Up(dsn); err != nil {
		t.Fatal(err)
	}
	check()
	if path := os.Getenv("SYNTHETIC_ACTIVITY_CSV"); path != "" {
		file, err := os.OpenFile(path, os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0600)
		if err != nil {
			t.Fatal(err)
		}
		tag, err := conn.PgConn().CopyTo(ctx, file, "COPY (SELECT * FROM movie_activity) TO STDOUT WITH CSV HEADER")
		if closeErr := file.Close(); closeErr != nil {
			t.Fatal(closeErr)
		}
		if err != nil || tag.RowsAffected() != 14 {
			t.Fatalf("copy activity: %v %v", tag, err)
		}
	}
}

func testPreviousAPI(t *testing.T, dsn string) {
	t.Helper()
	addr := freeAddress(t)
	binary := os.Getenv("PREVIOUS_API")
	if binary == "" {
		t.Fatal("set PREVIOUS_API to the schema-v3 API binary")
	}
	cmd := exec.CommandContext(t.Context(), binary)
	cmd.Env = append(os.Environ(), "HTTP_ADDR="+addr, "ALLOWED_ORIGIN="+e2eOrigin, "DATABASE_URL="+dsn, "JWT_SECRET="+e2eSecret, "REDIS_ADDR=", "METRICS_ADDR=", "RAG_GRPC_ADDR="+startFakeRAG(t))
	if err := cmd.Start(); err != nil {
		t.Fatal(err)
	}
	defer func() {
		if err := cmd.Process.Kill(); err != nil {
			t.Error(err)
		}
		if err := cmd.Wait(); err == nil {
			t.Error("expected process termination")
		}
	}()
	url := "http://" + addr
	waitForHealth(t, url+"/ready")
	code, body := do(t, http.DefaultClient, http.MethodPost, url+"/api/v1/auth/login", map[string]string{"email": "owner@example.org", "password": "password123"}, "")
	requireStatus(t, code, http.StatusOK, body)
	var auth struct {
		Token string `json:"access_token"`
	}
	unmarshal(t, body, &auth)
	code, body = do(t, http.DefaultClient, http.MethodGet, url+"/api/v1/history", nil, auth.Token)
	requireStatus(t, code, http.StatusOK, body)
	var history struct {
		Total int `json:"total"`
	}
	unmarshal(t, body, &history)
	if history.Total != 2 {
		t.Fatalf("history after rollback: %d", history.Total)
	}
}
