// Package router builds the HTTP router of the API service.
package router

import (
	"log/slog"
	"os"
	"path/filepath"

	"github.com/gin-gonic/gin"
	"github.com/gin-gonic/gin/binding"

	"github.com/ivanSaichkin/rag-movie-picker/backend/internal/interfaces/http/dto"
	"github.com/ivanSaichkin/rag-movie-picker/backend/internal/interfaces/http/handlers"
	"github.com/ivanSaichkin/rag-movie-picker/backend/internal/interfaces/http/server/middleware"
	platformmetrics "github.com/ivanSaichkin/rag-movie-picker/backend/internal/platform/metrics"
)

// Limiters holds the per-route rate limiting middleware. A nil limiter is
// skipped, which keeps router tests free of cache setup.
type Limiters struct {
	Login    gin.HandlerFunc
	Register gin.HandlerFunc
	Refresh  gin.HandlerFunc
	Guest    gin.HandlerFunc
}

// Params describes the handlers and middleware registered by the router.
type Params struct {
	Logger              *slog.Logger
	Health              *handlers.HealthHandler
	Auth                *handlers.AuthHandler
	Catalog             *handlers.CatalogHandler
	Recommendation      *handlers.RecommendationHandler
	Chats               *handlers.ChatHandler
	History             *handlers.HistoryHandler
	MovieEvent          gin.HandlerFunc
	UserMovies          *handlers.UserMovieHandler
	Authenticate        gin.HandlerFunc
	AllowedOrigin       string
	FrontendDir         string
	Posters             *handlers.PosterHandler
	RegistrationEnabled bool
	Metrics             *platformmetrics.Metrics
	Limiters            Limiters
}

// New assembles the middleware chain, the error handlers and the routes.
func New(params Params) *gin.Engine {
	if os.Getenv(gin.EnvGinMode) == "" {
		gin.SetMode(gin.ReleaseMode)
	}
	// Unknown JSON fields are rejected: the API contract is closed.
	binding.EnableDecoderDisallowUnknownFields = true

	engine := gin.New()
	engine.HandleMethodNotAllowed = true
	// Redirects would turn a typo in the path into a 301 instead of an
	// explicit error, so trailing-slash and fixed-path redirects are off.
	engine.RedirectTrailingSlash = false
	engine.RedirectFixedPath = false

	chain := []gin.HandlerFunc{
		middleware.RequestID(),
		middleware.Logging(params.Logger),
	}
	if params.Metrics != nil {
		chain = append(chain, middleware.Metrics(params.Metrics))
	}
	chain = append(chain, middleware.Recovery(), middleware.CheckOrigin(params.AllowedOrigin))
	engine.Use(chain...)

	engine.NoRoute(func(c *gin.Context) {
		dto.Abort(c, dto.CodeNotFound, "Ресурс не найден")
	})
	engine.NoMethod(func(c *gin.Context) {
		dto.Abort(c, dto.CodeMethodNotAllowed, "Метод не поддерживается")
	})

	if params.FrontendDir != "" {
		engine.StaticFile("/", filepath.Join(params.FrontendDir, "index.html"))
		for _, asset := range []string{"app.js", "api.js", "styles.css", "favicon.svg"} {
			engine.StaticFile("/"+asset, filepath.Join(params.FrontendDir, asset))
		}
	}

	engine.GET("/health", params.Health.Liveness)
	engine.GET("/ready", params.Health.Readiness)

	v1 := engine.Group("/api/v1")
	auth := v1.Group("/auth")
	if params.RegistrationEnabled {
		auth.POST("/register", with(params.Limiters.Register, params.Auth.Register)...)
	}
	auth.POST("/login", with(params.Limiters.Login, params.Auth.Login)...)
	auth.POST("/refresh", with(params.Limiters.Refresh, params.Auth.Refresh)...)
	auth.POST("/logout", params.Auth.Logout)
	auth.GET("/me", with(params.Authenticate, params.Auth.CurrentUser)...)

	if params.Posters != nil {
		v1.GET("/posters/:movie_id", params.Posters.Get)
		v1.HEAD("/posters/:movie_id", params.Posters.Get)
	}
	if params.Catalog != nil {
		v1.GET("/guest/catalog", params.Catalog.Catalog)
		v1.GET("/catalog", with(params.Authenticate, params.Catalog.Catalog)...)
		v1.GET("/movies/:movie_id", with(params.Authenticate, params.Catalog.Movie)...)
	}
	if params.Recommendation != nil {
		v1.POST("/guest/recommendations", with(params.Limiters.Guest, params.Recommendation.RecommendGuest)...)
		v1.POST("/recommendations", with(params.Authenticate, params.Recommendation.Recommend)...)
	}
	if params.Chats != nil {
		v1.GET("/chats", with(params.Authenticate, params.Chats.List)...)
		v1.GET("/chats/:id", with(params.Authenticate, params.Chats.Get)...)
		v1.DELETE("/chats/:id", with(params.Authenticate, params.Chats.Delete)...)
	}
	if params.History != nil {
		v1.GET("/history", with(params.Authenticate, params.History.List)...)
		v1.GET("/history/:id", with(params.Authenticate, params.History.Get)...)
		v1.DELETE("/history/:id", with(params.Authenticate, params.History.Delete)...)
	}
	if params.MovieEvent != nil {
		v1.POST("/movie-events", with(params.Authenticate, params.MovieEvent)...)
	}
	if params.UserMovies != nil {
		v1.GET("/my/movies", with(params.Authenticate, params.UserMovies.List)...)
		v1.PUT("/my/movies/:movie_id", with(params.Authenticate, params.UserMovies.Set)...)
		v1.DELETE("/my/movies/:movie_id", with(params.Authenticate, params.UserMovies.Delete)...)
	}

	return engine
}

// with skips nil middleware so that the same registration works in tests.
func with(handlers ...gin.HandlerFunc) []gin.HandlerFunc {
	kept := make([]gin.HandlerFunc, 0, len(handlers))
	for _, handler := range handlers {
		if handler != nil {
			kept = append(kept, handler)
		}
	}
	return kept
}
