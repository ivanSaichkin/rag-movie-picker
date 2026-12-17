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

type fakeSearchEvents struct {
	mu      sync.Mutex
	calls   int
	cutoffs []time.Time
	removed int64
	err     error
}

func (f *fakeSearchEvents) Record(context.Context, models.SearchEvent) error {
	return errors.New("unexpected call")
}

func (f *fakeSearchEvents) DeleteBefore(_ context.Context, cutoff time.Time) (int64, error) {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.calls++
	f.cutoffs = append(f.cutoffs, cutoff)
	return f.removed, f.err
}

func (f *fakeSearchEvents) snapshot() (int, []time.Time) {
	f.mu.Lock()
	defer f.mu.Unlock()
	return f.calls, append([]time.Time(nil), f.cutoffs...)
}

func TestSearchEventCleanerRunsOnStartAndStopsOnCancel(t *testing.T) {
	repo := &fakeSearchEvents{removed: 2}
	var buffer bytes.Buffer
	task := NewSearchEventCleaner(repo, slog.New(slog.NewJSONHandler(&buffer, nil)), 30*24*time.Hour)
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	task.Run(ctx)

	calls, cutoffs := repo.snapshot()
	if calls != 1 {
		t.Fatalf("DeleteBefore calls = %d, want 1", calls)
	}
	want := time.Now().Add(-30 * 24 * time.Hour)
	if len(cutoffs) != 1 || cutoffs[0].Sub(want).Abs() > time.Minute {
		t.Fatalf("cutoff = %v, want about %v", cutoffs, want)
	}
	if !strings.Contains(buffer.String(), "old search events removed") {
		t.Fatalf("removal must be logged, logs = %s", buffer.String())
	}
}

func TestSearchEventCleanerLogsFailure(t *testing.T) {
	repo := &fakeSearchEvents{err: errors.New("database is down")}
	var buffer bytes.Buffer
	task := NewSearchEventCleaner(repo, slog.New(slog.NewJSONHandler(&buffer, nil)), 30*24*time.Hour)
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	task.Run(ctx)

	if !strings.Contains(buffer.String(), "search event cleanup failed") {
		t.Fatalf("failure must be logged, logs = %s", buffer.String())
	}
	if !strings.Contains(buffer.String(), "database is down") {
		t.Fatalf("cause must be logged, logs = %s", buffer.String())
	}
}
