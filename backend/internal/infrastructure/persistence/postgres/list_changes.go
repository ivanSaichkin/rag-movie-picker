package postgres

import (
	"context"
	"errors"
	"fmt"

	"github.com/google/uuid"
	"github.com/jackc/pgx/v5"

	"github.com/ivanSaichkin/rag-movie-picker/backend/internal/domain/models"
	"github.com/ivanSaichkin/rag-movie-picker/backend/internal/domain/rules"
)

// Serialize even first inserts and retries for different movies with the same key.
func recordChange(ctx context.Context, tx pgx.Tx, userID uuid.UUID, movieID int64, after models.UserMovieUpdate) (bool, error) {
	if _, err := tx.Exec(ctx, "SELECT FROM users WHERE id=$1 FOR NO KEY UPDATE", userID); err != nil {
		return false, fmt.Errorf("lock list owner: %w", err)
	}
	request := models.ListRequestFrom(ctx)
	var same bool
	err := tx.QueryRow(ctx, `SELECT movie_id=$3 AND recommendation_id IS NOT DISTINCT FROM $4
 AND new_status IS NOT DISTINCT FROM NULLIF($5::text,'') AND new_liked IS NOT DISTINCT FROM $6
 FROM movie_list_changes WHERE user_id=$1 AND request_id=$2`, userID, request.ID, movieID, request.RecommendationID, string(after.Status), after.Liked).Scan(&same)
	if err == nil {
		if !same {
			return false, rules.ErrNotFound
		}
		return true, nil
	}
	if !errors.Is(err, pgx.ErrNoRows) {
		return false, fmt.Errorf("check list request: %w", err)
	}
	var before models.UserMovieUpdate
	err = tx.QueryRow(ctx, "SELECT status,liked FROM user_movies WHERE user_id=$1 AND movie_id=$2", userID, movieID).Scan(&before.Status, &before.Liked)
	if errors.Is(err, pgx.ErrNoRows) {
		if after.Status == "" {
			return false, rules.ErrNotFound
		}
	} else if err != nil {
		return false, fmt.Errorf("read previous list state: %w", err)
	}

	tag, err := tx.Exec(ctx, `INSERT INTO movie_list_changes
 (user_id,request_id,movie_id,recommendation_id,old_status,old_liked,new_status,new_liked,actions)
 SELECT $1,$2,$3::bigint,$4::uuid,NULLIF($5::text,''),$6,NULLIF($7::text,''),$8,$9
 WHERE $4::uuid IS NULL OR EXISTS (
 SELECT FROM search_history WHERE user_id=$1 AND response->>'recommendation_id'=$4::uuid::text
 AND response->'items' @> jsonb_build_array(jsonb_build_object('movie',jsonb_build_object('movie_id',$3::bigint)))
 )`, userID, request.ID, movieID, request.RecommendationID, string(before.Status), before.Liked, string(after.Status), after.Liked, rules.ListActions(before, after))
	if err != nil {
		return false, fmt.Errorf("record list change: %w", err)
	}
	if tag.RowsAffected() == 0 {
		return false, rules.ErrNotFound
	}
	return false, nil
}
