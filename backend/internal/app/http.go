package app

import (
	"log/slog"
	"time"

	"github.com/ivanSaichkin/rag-movie-picker/backend/internal/config"
	"github.com/ivanSaichkin/rag-movie-picker/backend/internal/infrastructure/adapters/posters"
	"github.com/ivanSaichkin/rag-movie-picker/backend/internal/infrastructure/adapters/router"
	"github.com/ivanSaichkin/rag-movie-picker/backend/internal/interfaces/http/handlers"
	"github.com/ivanSaichkin/rag-movie-picker/backend/internal/interfaces/http/server"
	"github.com/ivanSaichkin/rag-movie-picker/backend/internal/interfaces/http/server/middleware"
	platformmetrics "github.com/ivanSaichkin/rag-movie-picker/backend/internal/platform/metrics"
)

// newHTTPServer builds the handlers, the middleware chain and the HTTP server.
func newHTTPServer(cfg config.Config, logger *slog.Logger, infra *infrastructure, appServices *services, appMetrics *platformmetrics.Metrics) *server.Server {
	authHandler := handlers.NewAuthHandler(appServices.authenticationService, cfg.CookieSecure)
	catalogHandler := handlers.NewCatalogHandler(appServices.catalogService)
	recommendationHandler := handlers.NewRecommendationHandler(appServices.recommendationService)
	historyHandler := handlers.NewHistoryHandler(appServices.historyService)
	userMovieHandler := handlers.NewUserMovieHandler(appServices.userMovieService)
	healthHandler := handlers.NewHealthHandler(appServices.readinessCheck)

	posterStore, err := posters.New(cfg.PostersDir)
	if err != nil {
		logger.Warn("poster directory unavailable, using genre illustrations", "error", err)
		posterStore = &posters.Store{}
	}

	engine := router.New(router.Params{
		Posters:             handlers.NewPosterHandler(posterStore),
		Logger:              logger,
		Health:              healthHandler,
		Auth:                authHandler,
		Catalog:             catalogHandler,
		Recommendation:      recommendationHandler,
		Chats:               handlers.NewChatHandler(appServices.chatRepository),
		History:             historyHandler,
		MovieEvent:          handlers.RecordMovieEvent(appServices.movieEvents),
		UserMovies:          userMovieHandler,
		Authenticate:        middleware.Authenticate(appServices.tokenIssuer),
		AllowedOrigin:       cfg.AllowedOrigin,
		FrontendDir:         cfg.FrontendDir,
		RegistrationEnabled: cfg.RegistrationEnabled,
		Metrics:             appMetrics,
		Limiters: router.Limiters{
			Login:    middleware.RateLimit(infra.cache, "login", cfg.RateLimit.AuthPerMinute, time.Minute),
			Register: middleware.RateLimit(infra.cache, "register", cfg.RateLimit.RegisterPerHour, time.Hour),
			Refresh:  middleware.RateLimit(infra.cache, "refresh", cfg.RateLimit.RefreshPerMinute, time.Minute),
			Guest:    middleware.GuestSearchRateLimit(infra.cache, cfg.RateLimit.GuestSearchLimit()),
		},
	})

	return server.New(cfg.HTTPAddress, engine, logger)
}

// newMetricsServer starts a separate listener for Prometheus. It is optional:
// an empty METRICS_ADDR disables it.
func newMetricsServer(cfg config.Config, logger *slog.Logger, appMetrics *platformmetrics.Metrics) *server.Server {
	if appMetrics == nil || cfg.MetricsAddress == "" {
		return nil
	}
	return server.New(cfg.MetricsAddress, appMetrics.Handler(), logger)
}
