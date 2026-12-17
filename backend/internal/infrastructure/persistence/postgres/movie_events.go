package postgres

import (
	"context"
	"fmt"
	"time"

	"github.com/jackc/pgx/v5/pgxpool"

	"github.com/ivanSaichkin/rag-movie-picker/backend/internal/domain/models"
	"github.com/ivanSaichkin/rag-movie-picker/backend/internal/domain/ports"
)

// MovieEvents stores analytics records for likes and watchlists.
type MovieEvents struct {
	pool *pgxpool.Pool
}

// NewMovieEventRepository builds the analytics repository.
func NewMovieEventRepository(pool *pgxpool.Pool) *MovieEvents {
	return &MovieEvents{pool: pool}
}

// Record inserts one personal-list mutation event.
func (r *MovieEvents) Record(ctx context.Context, event models.MovieEvent) error {
	const query = `
INSERT INTO movie_events (
    request_id, user_id, movie_id, movie_title, operation,
    status_before, status_after, liked_before, liked_after
) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)`

	_, err := r.pool.Exec(ctx, query,
		event.RequestID,
		event.UserID,
		event.MovieID,
		event.MovieTitle,
		string(event.Operation),
		statusValue(event.StatusBefore),
		statusValue(event.StatusAfter),
		event.LikedBefore,
		event.LikedAfter,
	)
	if err != nil {
		return fmt.Errorf("record movie event: %w", err)
	}
	return nil
}

// DeleteBefore removes analytics records older than cutoff.
func (r *MovieEvents) DeleteBefore(ctx context.Context, cutoff time.Time) (int64, error) {
	tag, err := r.pool.Exec(ctx, `DELETE FROM movie_events WHERE created_at < $1`, cutoff)
	if err != nil {
		return 0, fmt.Errorf("delete old movie events: %w", err)
	}
	return tag.RowsAffected(), nil
}

func statusValue(status *models.UserMovieStatus) *string {
	if status == nil {
		return nil
	}
	value := string(*status)
	return &value
}

var _ ports.MovieEventRepository = (*MovieEvents)(nil)
