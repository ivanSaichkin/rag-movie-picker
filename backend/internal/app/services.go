package app

import (
	"fmt"
	"log/slog"

	ragv1 "github.com/ivanSaichkin/rag-movie-picker/pkg/ragapi/rag/v1"

	"github.com/ivanSaichkin/rag-movie-picker/backend/internal/config"
	"github.com/ivanSaichkin/rag-movie-picker/backend/internal/domain/ports"
	"github.com/ivanSaichkin/rag-movie-picker/backend/internal/infrastructure/adapters/password"
	"github.com/ivanSaichkin/rag-movie-picker/backend/internal/infrastructure/adapters/token"
	"github.com/ivanSaichkin/rag-movie-picker/backend/internal/infrastructure/clients/ragclient"
	"github.com/ivanSaichkin/rag-movie-picker/backend/internal/infrastructure/persistence/postgres"
	"github.com/ivanSaichkin/rag-movie-picker/backend/internal/infrastructure/services/auth"
	"github.com/ivanSaichkin/rag-movie-picker/backend/internal/infrastructure/services/catalog"
	"github.com/ivanSaichkin/rag-movie-picker/backend/internal/infrastructure/services/cleanup"
	"github.com/ivanSaichkin/rag-movie-picker/backend/internal/infrastructure/services/history"
	"github.com/ivanSaichkin/rag-movie-picker/backend/internal/infrastructure/services/movieevents"
	"github.com/ivanSaichkin/rag-movie-picker/backend/internal/infrastructure/services/recommendation"
	"github.com/ivanSaichkin/rag-movie-picker/backend/internal/infrastructure/services/usermovies"
	"github.com/ivanSaichkin/rag-movie-picker/backend/internal/interfaces/http/handlers"
	platformmetrics "github.com/ivanSaichkin/rag-movie-picker/backend/internal/platform/metrics"
)

// services is the application core: the readiness check, the business services
// and the background cleaner.
type services struct {
	readinessCheck        ports.ReadinessCheck
	authenticationService ports.AuthenticationService
	catalogService        ports.CatalogService
	recommendationService ports.RecommendationService
	chatRepository        ports.ChatRepository
	historyService        ports.HistoryService
	movieEvents           handlers.MovieEventRecorder
	userMovieService      ports.UserMovieService
	tokenIssuer           ports.AccessTokenIssuer
	cleaner               *cleanup.RefreshTokenCleaner
	searchEventCleaner    *cleanup.SearchEventCleaner
	movieEventCleaner     *cleanup.MovieEventCleaner
}

// newServices builds the repositories and services over the opened resources.
func newServices(infra *infrastructure, cfg config.Config, logger *slog.Logger, appMetrics *platformmetrics.Metrics) (*services, error) {
	readinessCheck, err := postgres.NewReadinessCheck(infra.pool)
	if err != nil {
		return nil, fmt.Errorf("build readiness check: %w", err)
	}

	users := postgres.NewUserRepository(infra.pool)
	refreshTokens := postgres.NewRefreshTokenRepository(infra.pool)

	hasher := password.NewArgon2idHasher(cfg.Argon2.Iterations, cfg.Argon2.MemoryMiB, cfg.Argon2.Parallelism)
	tokenIssuer := token.NewAccessTokenIssuer(cfg.JWTSecret, cfg.AccessTokenTTL)

	authenticationService, err := auth.NewAuthenticationService(
		users,
		refreshTokens,
		hasher,
		tokenIssuer,
		cfg.RefreshTokenTTL,
	)
	if err != nil {
		return nil, fmt.Errorf("build auth service: %w", err)
	}

	baseRAGClient := ragclient.NewRAGClient(ragv1.NewRagServiceClient(infra.ragConnection), cfg.RAGTimeout)
	var ragClient ports.RAGClient = baseRAGClient
	if appMetrics != nil {
		ragClient = ragclient.NewMeteredClient(baseRAGClient, appMetrics)
	}
	catalogService := catalog.NewService(ragClient, infra.cache, logger)
	historyRepository := postgres.NewHistoryRepository(infra.pool)
	userMovieRepository := postgres.NewUserMovieRepository(infra.pool)
	searchEventRepository := postgres.NewSearchEventRepository(infra.pool)
	movieEventRepository := postgres.NewMovieEventRepository(infra.pool)

	return &services{
		readinessCheck:        readinessCheck,
		authenticationService: authenticationService,
		catalogService:        catalogService,
		recommendationService: recommendation.NewService(catalogService, ragClient, historyRepository, searchEventRepository, logger),
		chatRepository:        historyRepository,
		historyService:        history.NewService(historyRepository),
		movieEvents:           movieevents.NewService(postgres.NewCardOpens(infra.pool)),
		userMovieService:      usermovies.NewService(userMovieRepository, ragClient, movieEventRepository, logger),
		tokenIssuer:           tokenIssuer,
		cleaner:               cleanup.NewRefreshTokenCleaner(refreshTokens, logger),
		searchEventCleaner:    cleanup.NewSearchEventCleaner(searchEventRepository, logger, cfg.AnalyticsRetention),
		movieEventCleaner:     cleanup.NewMovieEventCleaner(movieEventRepository, logger, cfg.AnalyticsRetention),
	}, nil
}
