package postgres

import (
	"context"
	"encoding/json"
	"fmt"
	"time"

	"github.com/jackc/pgx/v5/pgxpool"

	"github.com/ivanSaichkin/rag-movie-picker/backend/internal/domain/models"
	"github.com/ivanSaichkin/rag-movie-picker/backend/internal/domain/ports"
)

// SearchEvents stores compact analytics records in PostgreSQL.
type SearchEvents struct {
	pool *pgxpool.Pool
}

// NewSearchEventRepository builds the analytics repository.
func NewSearchEventRepository(pool *pgxpool.Pool) *SearchEvents {
	return &SearchEvents{pool: pool}
}

// Record inserts one search event. The caller treats failures as non-fatal:
// analytics availability must not affect the recommendation response.
func (r *SearchEvents) Record(ctx context.Context, event models.SearchEvent) error {
	filters, err := encodeStoredFilters(event.Filters)
	if err != nil {
		return fmt.Errorf("encode search event filters: %w", err)
	}
	items, err := json.Marshal(event.ResultItems)
	if err != nil {
		return fmt.Errorf("encode search event items: %w", err)
	}

	const query = `
INSERT INTO search_events (
    request_id, user_id, query, query_norm, filters,
    strategy_requested, strategy_used, mode, limit_requested,
    result_count, result_items, warnings, status, error_code,
    latency_ms, rag_duration_ms, history_id, source, recommendation_id
) VALUES (
    $1, $2, $3, $4, $5,
    $6, $7, $8, $9,
    $10, $11, $12, $13, $14,
    $15, $16, $17, $18, $19
)`

	_, err = r.pool.Exec(ctx, query,
		event.RequestID,
		event.UserID,
		event.Query,
		event.QueryNorm,
		filters,
		nullableString(event.StrategyRequested),
		event.StrategyUsed,
		event.Mode,
		event.LimitRequested,
		event.ResultCount,
		items,
		event.Warnings,
		string(event.Status),
		nullableString(event.ErrorCode),
		event.LatencyMS,
		event.RAGDurationMS,
		event.HistoryID,
		string(event.Source),
		nullableString(event.RecommendationID),
	)
	if err != nil {
		return fmt.Errorf("record search event: %w", err)
	}
	return nil
}

// DeleteBefore removes analytics records older than cutoff.
func (r *SearchEvents) DeleteBefore(ctx context.Context, cutoff time.Time) (int64, error) {
	tag, err := r.pool.Exec(ctx, `DELETE FROM search_events WHERE created_at < $1`, cutoff)
	if err != nil {
		return 0, fmt.Errorf("delete old search events: %w", err)
	}
	return tag.RowsAffected(), nil
}

func nullableString(value string) *string {
	if value == "" {
		return nil
	}
	return &value
}

var _ ports.SearchEventRepository = (*SearchEvents)(nil)
