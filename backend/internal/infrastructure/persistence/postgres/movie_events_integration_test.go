//go:build integration

package postgres_test

import (
	"context"
	"testing"
	"time"

	"github.com/ivanSaichkin/rag-movie-picker/backend/internal/domain/models"
	"github.com/ivanSaichkin/rag-movie-picker/backend/internal/infrastructure/persistence/postgres"
)

func TestMovieEventsRecordAndRetention(t *testing.T) {
	_, pool := newTestDatabase(t)
	ctx := context.Background()
	users := postgres.NewUserRepository(pool)
	user, err := users.Create(ctx, models.User{
		Email:        "movie-events@example.test",
		PasswordHash: "hash",
	})
	if err != nil {
		t.Fatalf("create user: %v", err)
	}

	likedBefore := false
	watched := models.UserMovieWatched
	want := models.UserMovieWantToWatch
	repo := postgres.NewMovieEventRepository(pool)
	event := models.MovieEvent{
		RequestID:    "movie-req-1",
		UserID:       user.ID,
		MovieID:      603,
		MovieTitle:   "The Matrix",
		Operation:    models.MovieEventOperationSet,
		StatusBefore: &watched,
		StatusAfter:  &watched,
		LikedBefore:  &likedBefore,
		LikedAfter:   boolPointer(true),
	}
	if err := repo.Record(ctx, event); err != nil {
		t.Fatalf("Record() error = %v", err)
	}

	remove := models.MovieEvent{
		RequestID:    "movie-req-2",
		UserID:       user.ID,
		MovieID:      603,
		MovieTitle:   "The Matrix",
		Operation:    models.MovieEventOperationDelete,
		StatusBefore: &want,
	}
	if err := repo.Record(ctx, remove); err != nil {
		t.Fatalf("Record(delete) error = %v", err)
	}

	var count int
	if err := pool.QueryRow(ctx, `SELECT count(*) FROM movie_events WHERE user_id = $1 AND movie_id = 603`, user.ID).Scan(&count); err != nil {
		t.Fatalf("count movie events: %v", err)
	}
	if count != 2 {
		t.Fatalf("movie events count = %d, want 2", count)
	}

	var (
		operation   string
		statusAfter *string
		likedAfter  *bool
	)
	if err := pool.QueryRow(ctx, `
		SELECT operation, status_after::text, liked_after
		FROM movie_events
		WHERE request_id = 'movie-req-1'
	`).Scan(&operation, &statusAfter, &likedAfter); err != nil {
		t.Fatalf("read set event: %v", err)
	}
	if operation != "set" || statusAfter == nil || *statusAfter != "watched" || likedAfter == nil || !*likedAfter {
		t.Fatalf("set event = operation %q status_after %v liked_after %v", operation, statusAfter, likedAfter)
	}

	if err := pool.QueryRow(ctx, `
		SELECT operation, status_after::text, liked_after
		FROM movie_events
		WHERE request_id = 'movie-req-2'
	`).Scan(&operation, &statusAfter, &likedAfter); err != nil {
		t.Fatalf("read delete event: %v", err)
	}
	if operation != "delete" || statusAfter != nil || likedAfter != nil {
		t.Fatalf("delete event = operation %q status_after %v liked_after %v", operation, statusAfter, likedAfter)
	}

	removed, err := repo.DeleteBefore(ctx, time.Now().Add(time.Hour))
	if err != nil {
		t.Fatalf("DeleteBefore() error = %v", err)
	}
	if removed != 2 {
		t.Fatalf("removed = %d, want 2", removed)
	}
}

func boolPointer(value bool) *bool {
	return &value
}
