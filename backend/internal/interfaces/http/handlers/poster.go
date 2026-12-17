package handlers

import (
	"errors"
	"io/fs"
	"log/slog"
	"net/http"
	"os"
	"strconv"

	"github.com/gin-gonic/gin"

	"github.com/ivanSaichkin/rag-movie-picker/backend/internal/interfaces/http/dto"
)

// PosterStore opens an optional localized image. The caller closes it.
type PosterStore interface {
	Open(movieID int64) (*os.File, error)
}

// PosterHandler serves public covers for recommendations and saved movies.
type PosterHandler struct {
	store PosterStore
}

// NewPosterHandler builds the public artwork handler.
func NewPosterHandler(store PosterStore) *PosterHandler {
	return &PosterHandler{store: store}
}

// Get returns an empty response when the client should keep its genre illustration.
func (h *PosterHandler) Get(c *gin.Context) {
	id, err := strconv.ParseInt(c.Param("movie_id"), 10, 64)
	if err != nil || id <= 0 {
		dto.Abort(c, dto.CodeValidationError, "Некорректный идентификатор фильма.")
		return
	}
	file, err := h.store.Open(id)
	if errors.Is(err, fs.ErrNotExist) {
		c.Header("Cache-Control", "public, max-age=300")
		c.Status(http.StatusNoContent)
		return
	}
	if err != nil {
		dto.Abort(c, dto.CodeInternal, "Не удалось открыть постер.")
		return
	}
	defer func() {
		if err := file.Close(); err != nil {
			slog.WarnContext(c.Request.Context(), "Failed to close poster", "movie_id", id, "error", err)
		}
	}()
	info, err := file.Stat()
	if err != nil || !info.Mode().IsRegular() {
		dto.Abort(c, dto.CodeInternal, "Не удалось прочитать постер.")
		return
	}
	c.Header("Content-Type", "image/jpeg")
	c.Header("X-Content-Type-Options", "nosniff")
	c.Header("Cache-Control", "public, max-age=86400")
	http.ServeContent(c.Writer, c.Request, "poster.jpg", info.ModTime(), file)
}
