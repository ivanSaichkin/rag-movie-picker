package models

import "github.com/google/uuid"

// CardOpenEvent identifies one action independently of HTTP retries.
type CardOpenEvent struct {
	UserID           uuid.UUID
	EventID          uuid.UUID
	Action           string
	MovieID          int64
	RecommendationID *uuid.UUID
}
