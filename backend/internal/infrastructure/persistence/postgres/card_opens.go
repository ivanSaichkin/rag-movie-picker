package postgres

import (
	"context"
	"fmt"

	"github.com/jackc/pgx/v5/pgxpool"

	"github.com/ivanSaichkin/rag-movie-picker/backend/internal/domain/models"
	"github.com/ivanSaichkin/rag-movie-picker/backend/internal/domain/rules"
)

// CardOpens stores authenticated users' movie card opens in PostgreSQL.
type CardOpens struct{ pool *pgxpool.Pool }

// NewCardOpens uses pool for event storage and recommendation checks.
func NewCardOpens(pool *pgxpool.Pool) *CardOpens { return &CardOpens{pool: pool} }

// Append checks membership and writes in a single snapshot. A retry never
// changes the original timestamp or attribution, even after history deletion.
func (r *CardOpens) Append(ctx context.Context, event models.CardOpenEvent) error {
	const query = `INSERT INTO movie_card_opens (user_id, event_id, action, movie_id, recommendation_id)
 SELECT $1, $2, $3, $4::bigint, $5::uuid
 WHERE $5::uuid IS NULL OR EXISTS (
    SELECT FROM search_history
    WHERE user_id = $1 AND response->>'recommendation_id' = $5::uuid::text
      AND response->'items' @> jsonb_build_array(jsonb_build_object('movie', jsonb_build_object('movie_id', $4::bigint)))
 )
 ON CONFLICT (user_id, event_id) DO NOTHING`
	result, err := r.pool.Exec(ctx, query, event.UserID, event.EventID, event.Action, event.MovieID, event.RecommendationID)
	if err != nil {
		return fmt.Errorf("insert movie event: %w", err)
	}
	if result.RowsAffected() == 0 {
		var replay bool
		err = r.pool.QueryRow(ctx, `SELECT EXISTS (
 SELECT FROM movie_card_opens WHERE user_id=$1 AND event_id=$2 AND action=$3
 AND movie_id=$4 AND recommendation_id IS NOT DISTINCT FROM $5
 )`, event.UserID, event.EventID, event.Action, event.MovieID, event.RecommendationID).Scan(&replay)
		if err != nil {
			return fmt.Errorf("check movie event replay: %w", err)
		}
		if !replay {
			return rules.ErrNotFound
		}
	}
	return nil
}
