package models

import "github.com/google/uuid"

// MovieEvent identifies one action independently of HTTP retries.
type MovieEvent struct {
	UserID           uuid.UUID
	EventID          uuid.UUID
	Action           string
	MovieID          int64
	RecommendationID *uuid.UUID
}
