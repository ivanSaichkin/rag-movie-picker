package ports

import (
	"context"
	"time"

	"github.com/ivanSaichkin/rag-movie-picker/backend/internal/domain/models"
)

// SearchEventRecorder stores compact analytics records for recommendations.
type SearchEventRecorder interface {
	Record(ctx context.Context, event models.SearchEvent) error
}

// SearchEventRepository also owns retention cleanup of analytics records.
type SearchEventRepository interface {
	SearchEventRecorder
	DeleteBefore(ctx context.Context, cutoff time.Time) (int64, error)
}
