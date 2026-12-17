package models

import (
	"time"

	"github.com/google/uuid"
)

// MovieEventOperation describes a successful mutation of a personal list.
type MovieEventOperation string

const (
	// MovieEventOperationSet creates or updates a personal-list entry.
	MovieEventOperationSet MovieEventOperation = "set"
	// MovieEventOperationDelete removes a personal-list entry.
	MovieEventOperationDelete MovieEventOperation = "delete"
)

// MovieEvent is an append-only analytics record for likes and watchlists. It
// captures both sides of a state transition so that conversions and rating
// changes remain queryable after the current user_movies row is removed.
type MovieEvent struct {
	ID           uuid.UUID
	RequestID    string
	UserID       uuid.UUID
	MovieID      int64
	MovieTitle   string
	CreatedAt    time.Time
	Operation    MovieEventOperation
	StatusBefore *UserMovieStatus
	StatusAfter  *UserMovieStatus
	LikedBefore  *bool
	LikedAfter   *bool
}
