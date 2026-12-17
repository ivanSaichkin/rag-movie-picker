package cleanup

import (
	"context"
	"log/slog"
	"time"

	"github.com/ivanSaichkin/rag-movie-picker/backend/internal/domain/ports"
)

const (
	defaultAnalyticsInterval  = 24 * time.Hour
	defaultAnalyticsRetention = 90 * 24 * time.Hour
)

// SearchEventCleaner removes analytics records older than the retention
// period. It runs independently of refresh-token cleanup.
type SearchEventCleaner struct {
	repo      ports.SearchEventRepository
	logger    *slog.Logger
	interval  time.Duration
	retention time.Duration
}

// NewSearchEventCleaner builds the analytics cleanup task.
func NewSearchEventCleaner(repo ports.SearchEventRepository, logger *slog.Logger, retention time.Duration) *SearchEventCleaner {
	if retention <= 0 {
		retention = defaultAnalyticsRetention
	}
	return &SearchEventCleaner{
		repo:      repo,
		logger:    logger,
		interval:  defaultAnalyticsInterval,
		retention: retention,
	}
}

// Run cleans up once at startup and then once a day until ctx is cancelled.
func (c *SearchEventCleaner) Run(ctx context.Context) {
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

func (c *SearchEventCleaner) cleanup(ctx context.Context) {
	removed, err := c.repo.DeleteBefore(ctx, time.Now().Add(-c.retention))
	if err != nil {
		c.logger.Warn("search event cleanup failed", "error", err)
		return
	}
	if removed > 0 {
		c.logger.Info("old search events removed", "count", removed)
	}
}
