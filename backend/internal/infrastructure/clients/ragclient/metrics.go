package ragclient

import (
	"context"
	"errors"
	"time"

	"github.com/ivanSaichkin/rag-movie-picker/backend/internal/domain/models"
	"github.com/ivanSaichkin/rag-movie-picker/backend/internal/domain/ports"
	"github.com/ivanSaichkin/rag-movie-picker/backend/internal/domain/rules"
	platformmetrics "github.com/ivanSaichkin/rag-movie-picker/backend/internal/platform/metrics"
)

// MeteredClient records RAG call count, latency and a bounded error class.
// It wraps the port, not the generated gRPC client, so every consumer and test
// sees the same instrumentation.
type MeteredClient struct {
	next    ports.RAGClient
	metrics *platformmetrics.Metrics
}

// NewMeteredClient wraps a RAG client with Prometheus metrics.
func NewMeteredClient(next ports.RAGClient, metrics *platformmetrics.Metrics) *MeteredClient {
	return &MeteredClient{next: next, metrics: metrics}
}

var _ ports.RAGClient = (*MeteredClient)(nil)

// Catalog records a GetCatalog call.
func (c *MeteredClient) Catalog(ctx context.Context) (models.Catalog, error) {
	start := time.Now()
	result, err := c.next.Catalog(ctx)
	c.observe("catalog", start, err)
	return result, err
}

// Movie records a GetMovie call.
func (c *MeteredClient) Movie(ctx context.Context, movieID int64) (models.MovieCard, error) {
	start := time.Now()
	result, err := c.next.Movie(ctx, movieID)
	c.observe("movie", start, err)
	return result, err
}

// Recommend records a Recommend call.
func (c *MeteredClient) Recommend(ctx context.Context, request models.RecommendationRequest) (models.Recommendation, error) {
	start := time.Now()
	result, err := c.next.Recommend(ctx, request)
	c.observe("recommend", start, err)
	return result, err
}

func (c *MeteredClient) observe(operation string, start time.Time, err error) {
	c.metrics.RAGRequests.WithLabelValues(operation, ragOutcome(err)).Inc()
	c.metrics.RAGDuration.WithLabelValues(operation).Observe(time.Since(start).Seconds())
}

// ragOutcome keeps labels bounded: no raw gRPC text or request data.
func ragOutcome(err error) string {
	switch {
	case err == nil:
		return "ok"
	case errors.Is(err, rules.ErrNotFound):
		return "not_found"
	case errors.Is(err, rules.ErrInvalidArgument):
		return "invalid_argument"
	case errors.Is(err, rules.ErrUnavailable):
		return "unavailable"
	case errors.Is(err, rules.ErrDeadlineExceeded):
		return "deadline_exceeded"
	default:
		return "internal"
	}
}
