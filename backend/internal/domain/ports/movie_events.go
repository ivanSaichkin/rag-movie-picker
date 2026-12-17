package ports

import (
	"context"
	"time"

	"github.com/ivanSaichkin/rag-movie-picker/backend/internal/domain/models"
)

// MovieEventRecorder stores compact analytics records for personal-list
// mutations.
type MovieEventRecorder interface {
	Record(ctx context.Context, event models.MovieEvent) error
}

// MovieEventRepository also owns retention cleanup of movie-list analytics.
type MovieEventRepository interface {
	MovieEventRecorder
	DeleteBefore(ctx context.Context, cutoff time.Time) (int64, error)
}
