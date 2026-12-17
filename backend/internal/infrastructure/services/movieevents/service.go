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

type Service struct{ store Store }

func NewService(store Store) *Service { return &Service{store: store} }

func (s *Service) Record(ctx context.Context, event models.CardOpenEvent) error {
	if event.UserID == uuid.Nil || event.EventID == uuid.Nil || event.MovieID <= 0 ||
		event.Action != "card_open" || (event.RecommendationID != nil && *event.RecommendationID == uuid.Nil) {
		return &rules.ValidationError{Message: "Некорректное событие открытия карточки."}
	}
	return s.store.Append(ctx, event)
}
