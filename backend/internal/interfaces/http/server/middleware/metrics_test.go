package middleware_test

import (
	"context"
	"net/http"
	"net/http/httptest"
	"testing"

	"github.com/gin-gonic/gin"
	"github.com/prometheus/client_golang/prometheus/testutil"

	"github.com/ivanSaichkin/rag-movie-picker/backend/internal/interfaces/http/server/middleware"
	platformmetrics "github.com/ivanSaichkin/rag-movie-picker/backend/internal/platform/metrics"
)

func TestMetricsUseRoutePatternAndStatus(t *testing.T) {
	gin.SetMode(gin.TestMode)
	appMetrics := platformmetrics.New()

	engine := gin.New()
	engine.Use(middleware.Metrics(appMetrics))
	engine.GET("/users/:id", func(c *gin.Context) {
		c.Status(http.StatusNoContent)
	})

	recorder := httptest.NewRecorder()
	request := httptest.NewRequestWithContext(context.Background(), http.MethodGet, "/users/42", nil)
	engine.ServeHTTP(recorder, request)

	if recorder.Code != http.StatusNoContent {
		t.Fatalf("status = %d, want 204", recorder.Code)
	}
	got := testutil.ToFloat64(appMetrics.HTTPRequests.WithLabelValues(http.MethodGet, "/users/:id", "204"))
	if got != 1 {
		t.Fatalf("request counter = %v, want 1", got)
	}
	if got := testutil.ToFloat64(appMetrics.HTTPInFlight); got != 0 {
		t.Fatalf("in-flight gauge = %v after request, want 0", got)
	}
}

func TestMetricsMarkUnmatchedRoutes(t *testing.T) {
	gin.SetMode(gin.TestMode)
	appMetrics := platformmetrics.New()

	engine := gin.New()
	engine.Use(middleware.Metrics(appMetrics))
	engine.GET("/known", func(c *gin.Context) {
		c.Status(http.StatusOK)
	})

	recorder := httptest.NewRecorder()
	engine.ServeHTTP(recorder, httptest.NewRequestWithContext(context.Background(), http.MethodGet, "/missing", nil))

	if recorder.Code != http.StatusNotFound {
		t.Fatalf("status = %d, want 404", recorder.Code)
	}
	got := testutil.ToFloat64(appMetrics.HTTPRequests.WithLabelValues(http.MethodGet, "unmatched", "404"))
	if got != 1 {
		t.Fatalf("unmatched request counter = %v, want 1", got)
	}
}

func TestMetricsNormalizeUnknownMethod(t *testing.T) {
	gin.SetMode(gin.TestMode)
	appMetrics := platformmetrics.New()

	engine := gin.New()
	engine.Use(middleware.Metrics(appMetrics))

	recorder := httptest.NewRecorder()
	request := httptest.NewRequestWithContext(context.Background(), "FOO", "/unknown", nil)
	engine.ServeHTTP(recorder, request)

	if recorder.Code != http.StatusNotFound {
		t.Fatalf("status = %d, want 404", recorder.Code)
	}
	got := testutil.ToFloat64(appMetrics.HTTPRequests.WithLabelValues("OTHER", "unmatched", "404"))
	if got != 1 {
		t.Fatalf("OTHER request counter = %v, want 1", got)
	}
}

func TestMetricsRecordsRecoveryStatus(t *testing.T) {
	gin.SetMode(gin.TestMode)
	appMetrics := platformmetrics.New()

	engine := gin.New()
	// Metrics must be outside Recovery: its deferred observation runs after
	// Recovery has written the final 500 status.
	engine.Use(middleware.Metrics(appMetrics), middleware.Recovery())
	engine.GET("/panic", func(*gin.Context) {
		panic("boom")
	})

	recorder := httptest.NewRecorder()
	engine.ServeHTTP(recorder, httptest.NewRequestWithContext(context.Background(), http.MethodGet, "/panic", nil))

	if recorder.Code != http.StatusInternalServerError {
		t.Fatalf("status = %d, want 500", recorder.Code)
	}
	if got := testutil.ToFloat64(appMetrics.HTTPRequests.WithLabelValues(http.MethodGet, "/panic", "500")); got != 1 {
		t.Fatalf("500 counter = %v, want 1", got)
	}
	if got := testutil.ToFloat64(appMetrics.HTTPRequests.WithLabelValues(http.MethodGet, "/panic", "200")); got != 0 {
		t.Fatalf("200 counter = %v, want 0", got)
	}
}
