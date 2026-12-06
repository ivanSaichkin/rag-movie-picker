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
