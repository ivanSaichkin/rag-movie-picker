// Package movieevents validates and records movie card opens.
package movieevents

import (
	"context"

	"github.com/google/uuid"

	"github.com/ivanSaichkin/rag-movie-picker/backend/internal/domain/models"
	"github.com/ivanSaichkin/rag-movie-picker/backend/internal/domain/rules"
)

// Store verifies any supplied source against the owner's snapshot on insert.
type Store interface {
	Append(ctx context.Context, event models.CardOpenEvent) error
}

// Service handles card opens with optional recommendation attribution.
type Service struct{ store Store }

// NewService creates a movie event service backed by store.
func NewService(store Store) *Service { return &Service{store: store} }

// Record validates a card open before passing it to the store.
func (s *Service) Record(ctx context.Context, event models.CardOpenEvent) error {
	if event.UserID == uuid.Nil || event.EventID == uuid.Nil || event.MovieID <= 0 ||
		event.Action != "card_open" || (event.RecommendationID != nil && *event.RecommendationID == uuid.Nil) {
		return &rules.ValidationError{Message: "Некорректное событие открытия карточки."}
	}
	return s.store.Append(ctx, event)
}
