package metrics_test

import (
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	platformmetrics "github.com/ivanSaichkin/rag-movie-picker/backend/internal/platform/metrics"
)

func TestHandlerExposesRegistry(t *testing.T) {
	metrics := platformmetrics.New()
	metrics.HTTPRequests.WithLabelValues(http.MethodGet, "/health", "200").Inc()

	recorder := httptest.NewRecorder()
	metrics.Handler().ServeHTTP(recorder, httptest.NewRequestWithContext(t.Context(), http.MethodGet, "/metrics", nil))

	if recorder.Code != http.StatusOK {
		t.Fatalf("status = %d, want 200", recorder.Code)
	}
	body, err := io.ReadAll(recorder.Body)
	if err != nil {
		t.Fatalf("read body: %v", err)
	}
	if !strings.Contains(string(body), `movie_picker_http_requests_total{method="GET",route="/health",status="200"} 1`) {
		t.Fatalf("metrics body does not contain the request counter:\n%s", body)
	}
}
