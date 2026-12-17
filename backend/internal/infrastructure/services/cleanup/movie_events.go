package cleanup

import (
	"context"
	"log/slog"
	"time"

	"github.com/ivanSaichkin/rag-movie-picker/backend/internal/domain/ports"
)

// MovieEventCleaner removes old like/watchlist analytics records.
type MovieEventCleaner struct {
	repo      ports.MovieEventRepository
	logger    *slog.Logger
	interval  time.Duration
	retention time.Duration
}

// NewMovieEventCleaner builds the personal-list analytics cleanup task.
func NewMovieEventCleaner(repo ports.MovieEventRepository, logger *slog.Logger, retention time.Duration) *MovieEventCleaner {
	if retention <= 0 {
		retention = defaultAnalyticsRetention
	}
	return &MovieEventCleaner{
		repo:      repo,
		logger:    logger,
		interval:  defaultAnalyticsInterval,
		retention: retention,
	}
}

// Run cleans up once at startup and then once a day until ctx is cancelled.
func (c *MovieEventCleaner) Run(ctx context.Context) {
	ticker := time.NewTicker(c.interval)
	defer ticker.Stop()

	c.cleanup(ctx)
	for {
		select {
		case <-ctx.Done():
			return
		case <-ticker.C:
			c.cleanup(ctx)
		}
	}
}

func (c *MovieEventCleaner) cleanup(ctx context.Context) {
	removed, err := c.repo.DeleteBefore(ctx, time.Now().Add(-c.retention))
	if err != nil {
		c.logger.Warn("movie event cleanup failed", "error", err)
		return
	}
	if removed > 0 {
		c.logger.Info("old movie events removed", "count", removed)
	}
}
