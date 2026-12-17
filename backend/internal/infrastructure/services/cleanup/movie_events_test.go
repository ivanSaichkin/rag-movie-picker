package cleanup

import (
	"bytes"
	"context"
	"errors"
	"log/slog"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/ivanSaichkin/rag-movie-picker/backend/internal/domain/models"
)

type fakeMovieEvents struct {
	mu      sync.Mutex
	calls   int
	cutoffs []time.Time
	removed int64
	err     error
}

func (f *fakeMovieEvents) Record(context.Context, models.MovieEvent) error {
	return errors.New("unexpected call")
}

func (f *fakeMovieEvents) DeleteBefore(_ context.Context, cutoff time.Time) (int64, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.calls++
	f.cutoffs = append(f.cutoffs, cutoff)
	return f.removed, f.err
}

func TestMovieEventCleanerRunsOnStartAndLogsRemoval(t *testing.T) {
	repo := &fakeMovieEvents{removed: 4}
	var buffer bytes.Buffer
	task := NewMovieEventCleaner(repo, slog.New(slog.NewJSONHandler(&buffer, nil)), 30*24*time.Hour)
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	task.Run(ctx)

	if repo.calls != 1 {
		t.Fatalf("DeleteBefore calls = %d, want 1", repo.calls)
	}
	if len(repo.cutoffs) != 1 {
		t.Fatalf("cutoffs = %v", repo.cutoffs)
	}
	want := time.Now().Add(-30 * 24 * time.Hour)
	if repo.cutoffs[0].Sub(want).Abs() > time.Minute {
		t.Fatalf("cutoff = %v, want about %v", repo.cutoffs[0], want)
	}
	if !strings.Contains(buffer.String(), "old movie events removed") {
		t.Fatalf("removal must be logged, logs = %s", buffer.String())
	}
}

func TestMovieEventCleanerLogsFailure(t *testing.T) {
	repo := &fakeMovieEvents{err: errors.New("database is down")}
	var buffer bytes.Buffer
	task := NewMovieEventCleaner(repo, slog.New(slog.NewJSONHandler(&buffer, nil)), 30*24*time.Hour)
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	task.Run(ctx)

	if !strings.Contains(buffer.String(), "movie event cleanup failed") {
		t.Fatalf("failure must be logged, logs = %s", buffer.String())
	}
}
