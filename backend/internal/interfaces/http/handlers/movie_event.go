package handlers

import (
	"context"
	"net/http"

	"github.com/gin-gonic/gin"
	"github.com/google/uuid"

	"github.com/ivanSaichkin/rag-movie-picker/backend/internal/domain/models"
	"github.com/ivanSaichkin/rag-movie-picker/backend/internal/interfaces/http/dto"
	"github.com/ivanSaichkin/rag-movie-picker/backend/internal/interfaces/http/server/middleware"
)

// MovieEventRecorder records a card open for an authenticated user.
type MovieEventRecorder interface {
	Record(context.Context, models.CardOpenEvent) error
}

// RecordMovieEvent binds the event to the user identified by the auth middleware.
func RecordMovieEvent(service MovieEventRecorder) gin.HandlerFunc {
	return func(c *gin.Context) {
		userID, ok := middleware.UserIDFrom(c)
		if !ok {
			dto.Abort(c, dto.CodeUnauthenticated, "Требуется авторизация.")
			return
		}
		var body struct {
			EventID          uuid.UUID  `json:"event_id"`
			Action           string     `json:"action"`
			MovieID          int64      `json:"movie_id"`
			RecommendationID *uuid.UUID `json:"recommendation_id"`
		}
		if !bindJSON(c, &body) {
			return
		}
		err := service.Record(c.Request.Context(), models.CardOpenEvent{
			UserID:           userID,
			EventID:          body.EventID,
			Action:           body.Action,
			MovieID:          body.MovieID,
			RecommendationID: body.RecommendationID,
		})
		if err != nil {
			respondServiceError(c, err, "record movie event", "Источник события не найден.")
			return
		}
		c.Status(http.StatusNoContent)
	}
}
