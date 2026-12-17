//go:build integration

package postgres_test

import (
	"context"
	"encoding/json"
	"testing"
	"time"

	"github.com/google/uuid"

	"github.com/ivanSaichkin/rag-movie-picker/backend/internal/domain/models"
	"github.com/ivanSaichkin/rag-movie-picker/backend/internal/infrastructure/persistence/postgres"
)

func TestSearchEventsRecordAndRetention(t *testing.T) {
	dsn, pool := newTestDatabase(t)
	ctx := context.Background()
	users := postgres.NewUserRepository(pool)
	user, err := users.Create(ctx, models.User{
		Email:        "analytics@example.test",
		PasswordHash: "hash",
	})
	if err != nil {
		t.Fatalf("create user: %v", err)
	}

	limit := 3
	ragMS := 95
	repo := postgres.NewSearchEventRepository(pool)
	authenticated := &user.ID
	event := models.SearchEvent{
		RequestID:         "req-analytics-1",
		UserID:            authenticated,
		Query:             "космос",
		QueryNorm:         "космос",
		Filters:           models.Filters{GenreIDs: []int64{878}},
		StrategyRequested: "hybrid",
		StrategyUsed:      "transformer",
		Mode:              "retrieval_only",
		LimitRequested:    &limit,
		ResultCount:       1,
		ResultItems: []models.SearchEventItem{
			{MovieID: 603, Title: "The Matrix", Rank: 1},
		},
		Warnings:      []string{"FEWER_RESULTS"},
		Status:        models.SearchEventStatusOK,
		LatencyMS:     110,
		RAGDurationMS: &ragMS,
		Source:        models.SearchEventSourceAuthenticated,
	}
	if err := repo.Record(ctx, event); err != nil {
		t.Fatalf("Record() error = %v", err)
	}

	guest := event
	guest.RequestID = "req-analytics-guest"
	guest.RecommendationID = uuid.NewString()
	guest.UserID = nil
	guest.Source = models.SearchEventSourceGuest
	if err := repo.Record(ctx, guest); err != nil {
		t.Fatalf("Record(guest) error = %v", err)
	}
	if err := repo.Record(ctx, guest); err == nil {
		t.Fatal("duplicate recommendation ID must be rejected")
	}
	if err := postgres.Down(dsn, 1); err != nil {
		t.Fatal(err)
	}
	if err := postgres.Up(dsn); err != nil {
		t.Fatal(err)
	}

	var (
		userID     uuid.UUID
		filtersRaw []byte
		itemsRaw   []byte
		queryNorm  string
		source     string
		status     string
		warnings   []string
	)
	if err := pool.QueryRow(ctx, `
		SELECT user_id, query_norm, filters, result_items, warnings, status, source
		FROM search_events WHERE request_id = 'req-analytics-1'
	`).Scan(&userID, &queryNorm, &filtersRaw, &itemsRaw, &warnings, &status, &source); err != nil {
		t.Fatalf("read authenticated event: %v", err)
	}
	if userID != user.ID {
		t.Fatalf("user_id = %s, want %s", userID, user.ID)
	}
	if queryNorm != "космос" || status != "ok" || source != "authenticated" {
		t.Fatalf("event fields = query=%q status=%q source=%q", queryNorm, status, source)
	}
	if len(warnings) != 1 || warnings[0] != "FEWER_RESULTS" {
		t.Fatalf("warnings = %v", warnings)
	}

	var filters struct {
		GenreIDs []int64 `json:"genre_ids"`
	}
	if err := json.Unmarshal(filtersRaw, &filters); err != nil {
		t.Fatalf("decode filters: %v", err)
	}
	if len(filters.GenreIDs) != 1 || filters.GenreIDs[0] != 878 {
		t.Fatalf("filters = %+v", filters)
	}
	var items []models.SearchEventItem
	if err := json.Unmarshal(itemsRaw, &items); err != nil {
		t.Fatalf("decode items: %v", err)
	}
	if len(items) != 1 || items[0].MovieID != 603 || items[0].Title != "The Matrix" {
		t.Fatalf("items = %+v", items)
	}

	var guestUser *uuid.UUID
	if err := pool.QueryRow(ctx, `
		SELECT user_id FROM search_events WHERE recommendation_id = $1 AND request_id = 'req-analytics-guest'
	`, guest.RecommendationID).Scan(&guestUser); err != nil {
		t.Fatalf("read guest event: %v", err)
	}
	if guestUser != nil {
		t.Fatalf("guest user_id = %s, want NULL", guestUser)
	}

	removed, err := repo.DeleteBefore(ctx, time.Now().Add(time.Hour))
	if err != nil {
		t.Fatalf("DeleteBefore() error = %v", err)
	}
	if removed != 2 {
		t.Fatalf("removed = %d, want 2", removed)
	}
	var count int
	if err := pool.QueryRow(ctx, `SELECT count(*) FROM search_events`).Scan(&count); err != nil {
		t.Fatalf("count events: %v", err)
	}
	if count != 0 {
		t.Fatalf("remaining events = %d, want 0", count)
	}
}
