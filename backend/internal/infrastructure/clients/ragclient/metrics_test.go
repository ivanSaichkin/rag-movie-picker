package ragclient_test

import (
	"context"
	"errors"
	"testing"

	"github.com/prometheus/client_golang/prometheus/testutil"

	"github.com/ivanSaichkin/rag-movie-picker/backend/internal/domain/models"
	"github.com/ivanSaichkin/rag-movie-picker/backend/internal/domain/rules"
	"github.com/ivanSaichkin/rag-movie-picker/backend/internal/infrastructure/clients/ragclient"
	platformmetrics "github.com/ivanSaichkin/rag-movie-picker/backend/internal/platform/metrics"
)

type fakeMeteredRAG struct {
	err error
}

func (f fakeMeteredRAG) Catalog(context.Context) (models.Catalog, error) {
	return models.Catalog{}, f.err
}

func (f fakeMeteredRAG) Movie(context.Context, int64) (models.MovieCard, error) {
	return models.MovieCard{}, f.err
}

func (f fakeMeteredRAG) Recommend(context.Context, models.RecommendationRequest) (models.Recommendation, error) {
	return models.Recommendation{}, f.err
}

func TestMeteredClientRecordsSuccess(t *testing.T) {
	appMetrics := platformmetrics.New()
	client := ragclient.NewMeteredClient(fakeMeteredRAG{}, appMetrics)

	if _, err := client.Catalog(context.Background()); err != nil {
		t.Fatalf("Catalog() error = %v", err)
	}
	if got := testutil.ToFloat64(appMetrics.RAGRequests.WithLabelValues("catalog", "ok")); got != 1 {
		t.Fatalf("catalog ok counter = %v, want 1", got)
	}
}

func TestMeteredClientClassifiesErrors(t *testing.T) {
	cases := []struct {
		name    string
		err     error
		outcome string
	}{
		{"not found", rules.ErrNotFound, "not_found"},
		{"invalid argument", rules.ErrInvalidArgument, "invalid_argument"},
		{"unavailable", rules.ErrUnavailable, "unavailable"},
		{"deadline", rules.ErrDeadlineExceeded, "deadline_exceeded"},
		{"unexpected", errors.New("boom"), "internal"},
	}
	for _, testCase := range cases {
		t.Run(testCase.name, func(t *testing.T) {
			appMetrics := platformmetrics.New()
			client := ragclient.NewMeteredClient(fakeMeteredRAG{err: testCase.err}, appMetrics)

			if _, err := client.Movie(context.Background(), 603); !errors.Is(err, testCase.err) {
				t.Fatalf("Movie() error = %v, want %v", err, testCase.err)
			}
			if got := testutil.ToFloat64(appMetrics.RAGRequests.WithLabelValues("movie", testCase.outcome)); got != 1 {
				t.Fatalf("%s counter = %v, want 1", testCase.outcome, got)
			}
		})
	}
}
