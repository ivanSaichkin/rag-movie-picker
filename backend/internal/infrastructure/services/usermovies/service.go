// Package usermovies manages the personal lists of a user.
package usermovies

import (
	"context"
	"errors"
	"log/slog"

	"github.com/google/uuid"

	"github.com/ivanSaichkin/rag-movie-picker/backend/internal/domain/models"
	"github.com/ivanSaichkin/rag-movie-picker/backend/internal/domain/ports"
	"github.com/ivanSaichkin/rag-movie-picker/backend/internal/domain/rules"
	"github.com/ivanSaichkin/rag-movie-picker/backend/internal/platform/requestid"
)

var _ ports.UserMovieService = (*Service)(nil)

// Service implements ports.UserMovieService. The movie card is taken from RAG
// on the first write and stored as a snapshot; later status changes never
// refresh it.
type Service struct {
	repository ports.UserMovieRepository
	rag        ports.RAGClient
	events     ports.MovieEventRecorder
	logger     *slog.Logger
}

// NewService builds the personal list service.
func NewService(repository ports.UserMovieRepository, rag ports.RAGClient, events ports.MovieEventRecorder, logger *slog.Logger) *Service {
	if logger == nil {
		logger = slog.Default()
	}
	return &Service{repository: repository, rag: rag, events: events, logger: logger}
}

// Set creates or updates the list entry. An unknown movie is looked up in RAG,
// so the snapshot comes from the catalog rather than from the browser. A
// successful state transition is recorded as a best-effort analytics event.
func (s *Service) Set(ctx context.Context, userID uuid.UUID, movieID int64, update models.UserMovieUpdate) (models.UserMovie, error) {
	if err := rules.ValidateUserMovieUpdate(update); err != nil {
		return models.UserMovie{}, err
	}
	liked := rules.NormalizedUserMovieLiked(update)

	existing, err := s.repository.Find(ctx, userID, movieID)
	switch {
	case err == nil:
		before := existing
		existing.Status = update.Status
		existing.Liked = liked
		saved, err := s.repository.Save(ctx, existing)
		if err != nil {
			return models.UserMovie{}, err
		}
		if before.Status != saved.Status || !sameBool(before.Liked, saved.Liked) {
			s.recordMovieEvent(ctx, userID, movieID, models.MovieEventOperationSet, saved.Movie.Title,
				&before.Status, &saved.Status, before.Liked, saved.Liked)
		}
		return saved, nil
	case errors.Is(err, rules.ErrNotFound):
		card, err := s.rag.Movie(ctx, movieID)
		if err != nil {
			return models.UserMovie{}, err
		}
		saved, err := s.repository.Save(ctx, models.UserMovie{
			UserID:  userID,
			MovieID: movieID,
			Status:  update.Status,
			Liked:   liked,
			Movie:   card,
		})
		if err != nil {
			return models.UserMovie{}, err
		}
		s.recordMovieEvent(ctx, userID, movieID, models.MovieEventOperationSet, saved.Movie.Title,
			nil, &saved.Status, nil, saved.Liked)
		return saved, nil
	default:
		return models.UserMovie{}, err
	}
}

// Delete removes the entry; a missing entry is reported as not found.
func (s *Service) Delete(ctx context.Context, userID uuid.UUID, movieID int64) error {
	existing, err := s.repository.Find(ctx, userID, movieID)
	if err != nil {
		return err
	}
	deleted, err := s.repository.Delete(ctx, userID, movieID)
	if err != nil {
		return err
	}
	if !deleted {
		return rules.ErrNotFound
	}
	s.recordMovieEvent(ctx, userID, movieID, models.MovieEventOperationDelete, existing.Movie.Title,
		&existing.Status, nil, existing.Liked, nil)
	return nil
}

func (s *Service) recordMovieEvent(ctx context.Context, userID uuid.UUID, movieID int64, operation models.MovieEventOperation, title string, statusBefore, statusAfter *models.UserMovieStatus, likedBefore, likedAfter *bool) {
	if s.events == nil {
		return
	}
	requestID := requestid.FromContext(ctx)
	if requestID == "" {
		s.logger.Warn("movie event skipped: missing request id")
		return
	}
	event := models.MovieEvent{
		RequestID:    requestID,
		UserID:       userID,
		MovieID:      movieID,
		MovieTitle:   title,
		Operation:    operation,
		StatusBefore: statusBefore,
		StatusAfter:  statusAfter,
		LikedBefore:  likedBefore,
		LikedAfter:   likedAfter,
	}
	if err := s.events.Record(ctx, event); err != nil {
		s.logger.With("request_id", requestID).Warn("movie event was not stored", "error", err)
	}
}

func sameBool(left, right *bool) bool {
	if left == nil || right == nil {
		return left == right
	}
	return *left == *right
}

// List returns one page of the user's list for the status.
func (s *Service) List(ctx context.Context, userID uuid.UUID, status models.UserMovieStatus, page, pageSize int) (models.UserMoviePage, error) {
	offset := (page - 1) * pageSize
	items, total, err := s.repository.List(ctx, userID, status, pageSize, offset)
	if err != nil {
		return models.UserMoviePage{}, err
	}
	return models.UserMoviePage{Items: items, Page: page, PageSize: pageSize, Total: total}, nil
}
