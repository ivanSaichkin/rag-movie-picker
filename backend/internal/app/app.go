// Package app wires the service dependencies and runs the HTTP server.
package app

import (
	"context"
	"fmt"
	"log/slog"
	"sync"

	"golang.org/x/sync/errgroup"

	"github.com/ivanSaichkin/rag-movie-picker/backend/internal/config"
	"github.com/ivanSaichkin/rag-movie-picker/backend/internal/infrastructure/persistence/postgres"
	"github.com/ivanSaichkin/rag-movie-picker/backend/internal/infrastructure/services/cleanup"
	"github.com/ivanSaichkin/rag-movie-picker/backend/internal/interfaces/http/server"
	platformmetrics "github.com/ivanSaichkin/rag-movie-picker/backend/internal/platform/metrics"
)

// App is the composed API service.
type App struct {
	logger         *slog.Logger
	infrastructure *infrastructure
	server         *server.Server
	metricsServer  *server.Server
	cleaner        *cleanup.RefreshTokenCleaner
	searchEvents   *cleanup.SearchEventCleaner
	movieEvents    *cleanup.MovieEventCleaner
}

// New builds the service through the factories in this package: resources,
// application services, then the HTTP layer.
func New(ctx context.Context, cfg config.Config, logger *slog.Logger) (*App, error) {
	appMetrics := platformmetrics.New()

	infra, err := newInfrastructure(ctx, cfg, logger)
	if err != nil {
		return nil, err
	}
	if err := postgres.RegisterPoolMetrics(appMetrics.Registry, infra.pool); err != nil {
		infra.Close(logger)
		return nil, fmt.Errorf("register database metrics: %w", err)
	}

	appServices, err := newServices(infra, cfg, logger, appMetrics)
	if err != nil {
		infra.Close(logger)
		return nil, err
	}

	return &App{
		logger:         logger,
		infrastructure: infra,
		server:         newHTTPServer(cfg, logger, infra, appServices, appMetrics),
		metricsServer:  newMetricsServer(cfg, logger, appMetrics),
		cleaner:        appServices.cleaner,
		searchEvents:   appServices.searchEventCleaner,
		movieEvents:    appServices.movieEventCleaner,
	}, nil
}

// Run serves requests and runs background maintenance until ctx is cancelled.
func (a *App) Run(ctx context.Context) error {
	defer a.infrastructure.Close(a.logger)

	group, groupCtx := errgroup.WithContext(ctx)

	group.Go(func() error {
		a.cleaner.Run(groupCtx)
		return nil
	})
	group.Go(func() error {
		a.searchEvents.Run(groupCtx)
		return nil
	})
	group.Go(func() error {
		a.movieEvents.Run(groupCtx)
		return nil
	})
	group.Go(func() error {
		return a.server.Run(groupCtx)
	})

	var metricsGroup sync.WaitGroup
	if a.metricsServer != nil {
		metricsGroup.Add(1)
		go func() {
			defer metricsGroup.Done()
			if err := a.metricsServer.Run(groupCtx); err != nil {
				// Monitoring availability must not take the public API down.
				a.logger.Error("metrics server stopped", "error", err)
			}
		}()
	}

	err := group.Wait()
	metricsGroup.Wait()
	return err
}
