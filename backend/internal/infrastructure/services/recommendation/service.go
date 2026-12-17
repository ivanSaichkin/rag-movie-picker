// Package recommendation validates search requests, calls RAG and stores the
// result snapshot in the history.
package recommendation

import (
	"context"
	"errors"
	"fmt"
	"log/slog"
	"time"

	"github.com/google/uuid"

	"github.com/ivanSaichkin/rag-movie-picker/backend/internal/domain/models"
	"github.com/ivanSaichkin/rag-movie-picker/backend/internal/domain/ports"
	"github.com/ivanSaichkin/rag-movie-picker/backend/internal/domain/rules"
	"github.com/ivanSaichkin/rag-movie-picker/backend/internal/platform/requestid"
)

var _ ports.RecommendationService = (*Service)(nil)

// SnapshotStore verifies ownership and persists a completed turn.
type SnapshotStore interface {
	Create(ctx context.Context, entry models.HistoryEntry) (models.HistoryEntry, error)
	CheckChat(ctx context.Context, userID, chatID uuid.UUID) error
}

// Service implements ports.RecommendationService.
type Service struct {
	catalog ports.CatalogService
	rag     ports.RAGClient
	history SnapshotStore
	events  ports.SearchEventRecorder
	logger  *slog.Logger
}

// NewService builds the recommendation service.
func NewService(catalog ports.CatalogService, rag ports.RAGClient, history SnapshotStore, events ports.SearchEventRecorder, logger *slog.Logger) *Service {
	return &Service{catalog: catalog, rag: rag, history: history, events: events, logger: logger}
}

// Recommend validates the request against the catalog, calls RAG and stores the
// snapshot. A failed snapshot is reported as a warning, not as a request error:
// the user still gets the result.
func (s *Service) Recommend(ctx context.Context, userID uuid.UUID, request models.RecommendationRequest) (models.RecommendationResult, error) {
	return s.recommend(ctx, &userID, request)
}

// RecommendGuest uses retrieval only, even if the client requests generation.
func (s *Service) RecommendGuest(ctx context.Context, request models.RecommendationRequest) (models.RecommendationResult, error) {
	if request.ChatID != nil {
		return models.RecommendationResult{}, &rules.ValidationError{Message: "Для продолжения сохранённого чата требуется вход."}
	}
	request.DisableLLM = true
	request.GenerateExplanations = new(bool)
	return s.recommend(ctx, nil, request)
}

func (s *Service) recommend(ctx context.Context, userID *uuid.UUID, request models.RecommendationRequest) (result models.RecommendationResult, err error) {
	start := time.Now()
	// Only an ID minted for this RAG call can link a search to its impressions.
	request.RecommendationID = ""
	request.Query = rules.NormalizeQuery(request.Query)
	if err := rules.ValidateQuery(request.Query); err != nil {
		return models.RecommendationResult{}, err
	}

	if request.ChatID != nil && userID != nil {
		if err := s.history.CheckChat(ctx, *userID, *request.ChatID); err != nil {
			return models.RecommendationResult{}, err
		}
	}

	var ragDuration *int
	defer func() {
		s.recordSearchEvent(ctx, userID, request, result, err, time.Since(start), ragDuration)
	}()

	catalog, err := s.catalog.Catalog(ctx)
	if err != nil {
		return models.RecommendationResult{}, err
	}
	if err := rules.ValidateFilters(request.Filters, catalog); err != nil {
		return models.RecommendationResult{}, err
	}
	if err := rules.ValidateStrategy(request.Strategy, catalog); err != nil {
		return models.RecommendationResult{}, err
	}

	limit, err := rules.ResolveLimit(request.Limit, catalog)
	if err != nil {
		return models.RecommendationResult{}, err
	}
	request.Limit = &limit

	id, err := uuid.NewRandom()
	if err != nil {
		return models.RecommendationResult{}, fmt.Errorf("generate recommendation ID: %w", err)
	}
	request.RecommendationID = id.String()
	ragStarted := time.Now()
	response, err := s.rag.Recommend(ctx, request)
	if err != nil {
		return models.RecommendationResult{}, err
	}
	duration := int(time.Since(ragStarted).Milliseconds())
	ragDuration = &duration

	response.RecommendationID = request.RecommendationID
	result = models.RecommendationResult{Response: response}
	if userID == nil {
		return result, nil
	}
	entry, err := s.history.Create(ctx, models.HistoryEntry{
		UserID:         *userID,
		ChatID:         request.ChatID,
		Query:          request.Query,
		Filters:        request.Filters,
		RequestedLimit: limit,
		Response:       response,
	})
	if err != nil {
		if errors.Is(err, rules.ErrNotFound) {
			return models.RecommendationResult{}, err
		}
		s.logger.Warn("history snapshot was not stored", "error", err)
		result.Response.Warnings = append(result.Response.Warnings, models.Warning{
			Code:    models.WarningHistoryNotSaved,
			Message: "История не сохранена.",
		})
		return result, nil
	}

	result.ChatID = entry.ChatID
	result.HistoryID = &entry.ID
	return result, nil
}

// recordSearchEvent stores a compact analytics record. It is deliberately
// best-effort: a failed analytics write never changes the recommendation
// response. Validation failures are not analytics events.
func (s *Service) recordSearchEvent(ctx context.Context, userID *uuid.UUID, request models.RecommendationRequest, result models.RecommendationResult, resultErr error, elapsed time.Duration, ragDuration *int) {
	if s.events == nil {
		return
	}
	var validationErr *rules.ValidationError
	if errors.As(resultErr, &validationErr) {
		return
	}

	requestID := requestid.FromContext(ctx)
	if requestID == "" {
		s.logger.Warn("search event skipped: missing request id")
		return
	}

	items := make([]models.SearchEventItem, 0, len(result.Response.Items))
	for index, item := range result.Response.Items {
		items = append(items, models.SearchEventItem{
			MovieID: item.Movie.MovieID,
			Title:   item.Movie.Title,
			Rank:    index + 1,
		})
	}
	warnings := make([]string, 0, len(result.Response.Warnings))
	for _, warning := range result.Response.Warnings {
		warnings = append(warnings, warning.Code)
	}

	source := models.SearchEventSourceGuest
	if userID != nil {
		source = models.SearchEventSourceAuthenticated
	}
	status := models.SearchEventStatusOK
	if resultErr != nil {
		status = models.SearchEventStatusError
	}

	event := models.SearchEvent{
		RequestID:         requestID,
		RecommendationID:  request.RecommendationID,
		UserID:            userID,
		Query:             request.Query,
		QueryNorm:         rules.NormalizeQueryForStats(request.Query),
		Filters:           request.Filters,
		StrategyRequested: requestedStrategy(request.Strategy),
		StrategyUsed:      result.Response.StrategyUsed,
		Mode:              result.Response.Mode,
		LimitRequested:    request.Limit,
		ResultCount:       len(items),
		ResultItems:       items,
		Warnings:          warnings,
		Status:            status,
		ErrorCode:         searchEventErrorCode(resultErr),
		LatencyMS:         int(elapsed.Milliseconds()),
		RAGDurationMS:     ragDuration,
		HistoryID:         result.HistoryID,
		Source:            source,
	}
	if recordErr := s.events.Record(ctx, event); recordErr != nil {
		s.logger.With("request_id", requestID).Warn("search event was not stored", "error", recordErr)
	}
}

func requestedStrategy(strategy *string) string {
	if strategy == nil {
		return ""
	}
	return *strategy
}

func searchEventErrorCode(err error) string {
	switch {
	case err == nil:
		return ""
	case errors.Is(err, rules.ErrInvalidArgument):
		return "VALIDATION_ERROR"
	case errors.Is(err, rules.ErrNotFound):
		return "NOT_FOUND"
	case errors.Is(err, rules.ErrUnavailable):
		return "DEPENDENCY_UNAVAILABLE"
	case errors.Is(err, rules.ErrDeadlineExceeded):
		return "DEADLINE_EXCEEDED"
	default:
		return "INTERNAL"
	}
}
