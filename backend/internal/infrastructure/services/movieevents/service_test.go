package movieevents

import (
	"context"
	"errors"
	"testing"

	"github.com/google/uuid"

	"github.com/ivanSaichkin/rag-movie-picker/backend/internal/domain/models"
	"github.com/ivanSaichkin/rag-movie-picker/backend/internal/domain/rules"
)

type recordingStore struct{ events []models.CardOpenEvent }

func (s *recordingStore) Append(_ context.Context, event models.CardOpenEvent) error {
	s.events = append(s.events, event)
	return nil
}

func TestRecord(t *testing.T) {
	store := &recordingStore{}
	service := NewService(store)
	event := models.CardOpenEvent{UserID: uuid.New(), EventID: uuid.New(), Action: "card_open", MovieID: 603}
	for _, invalid := range []func(*models.CardOpenEvent){
		func(e *models.CardOpenEvent) { e.UserID = uuid.Nil },
		func(e *models.CardOpenEvent) { e.EventID = uuid.Nil },
		func(e *models.CardOpenEvent) { e.Action = "visible" },
		func(e *models.CardOpenEvent) { e.MovieID = 0 },
		func(e *models.CardOpenEvent) { e.RecommendationID = new(uuid.UUID) },
	} {
		bad := event
		invalid(&bad)
		var validation *rules.ValidationError
		if err := service.Record(t.Context(), bad); !errors.As(err, &validation) {
			t.Fatalf("%+v: %v", bad, err)
		}
	}
	id := uuid.New()
	for _, source := range []*uuid.UUID{nil, &id} {
		event.EventID = uuid.New()
		event.RecommendationID = source
		if err := service.Record(t.Context(), event); err != nil {
			t.Fatal(err)
		}
	}
	if len(store.events) != 2 || store.events[0].RecommendationID != nil || store.events[1] != event {
		t.Fatalf("stored %+v", store.events)
	}
}
