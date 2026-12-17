package recommendation_test

import (
	"context"
	"encoding/json"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"reflect"
	"strings"
	"testing"
	"time"

	"github.com/gin-gonic/gin"
	"github.com/google/uuid"

	"github.com/ivanSaichkin/rag-movie-picker/backend/internal/domain/models"
	"github.com/ivanSaichkin/rag-movie-picker/backend/internal/domain/rules"
	"github.com/ivanSaichkin/rag-movie-picker/backend/internal/infrastructure/adapters/token"
	"github.com/ivanSaichkin/rag-movie-picker/backend/internal/infrastructure/services/history"
	"github.com/ivanSaichkin/rag-movie-picker/backend/internal/infrastructure/services/recommendation"
	"github.com/ivanSaichkin/rag-movie-picker/backend/internal/interfaces/http/dto"
	"github.com/ivanSaichkin/rag-movie-picker/backend/internal/interfaces/http/handlers"
	"github.com/ivanSaichkin/rag-movie-picker/backend/internal/interfaces/http/server/middleware"
)

type snapshotHistory struct{ fakeHistory }

func (h *snapshotHistory) Get(_ context.Context, owner, id uuid.UUID) (models.HistoryEntry, error) {
	if owner != h.entry.UserID || id != h.id {
		return models.HistoryEntry{}, rules.ErrNotFound
	}
	entry := h.entry
	entry.ID = id
	return entry, nil
}

func TestRetrievalOnlyHTTPHistory(t *testing.T) {
	store := &snapshotHistory{fakeHistory{id: uuid.New()}}
	rag := &fakeRAG{response: models.Recommendation{
		Mode: "retrieval_only", StrategyUsed: "hybrid",
		Items: []models.RecommendedMovie{
			{Movie: models.MovieCard{MovieID: 9, Title: "B"}},
			{Movie: models.MovieCard{MovieID: 2, Title: "A"}},
		},
	}}
	service := recommendation.NewService(&fakeCatalog{catalog: catalogFixture()}, rag, store, nil, slog.Default())
	search := handlers.NewRecommendationHandler(service)
	issuer := token.NewAccessTokenIssuer(uuid.NewString(), time.Minute)
	access, _, err := issuer.IssueAccessToken(testUserID)
	if err != nil {
		t.Fatal(err)
	}
	api := gin.New()
	api.POST("/guest/recommendations", search.RecommendGuest)
	api.POST("/recommendations", middleware.Authenticate(issuer), search.Recommend)
	api.GET("/history/:id", middleware.Authenticate(issuer), handlers.NewHistoryHandler(history.NewService(store)).Get)

	call := func(method, path, body string, target any) {
		t.Helper()
		req := httptest.NewRequestWithContext(t.Context(), method, path, strings.NewReader(body))
		req.Header.Set("Content-Type", "application/json")
		if path != "/guest/recommendations" {
			req.Header.Set("Authorization", "Bearer "+access)
		}
		recorder := httptest.NewRecorder()
		api.ServeHTTP(recorder, req)
		if recorder.Code != http.StatusOK {
			t.Fatalf("%s: %d %s", path, recorder.Code, recorder.Body)
		}
		if err := json.Unmarshal(recorder.Body.Bytes(), target); err != nil {
			t.Fatal(err)
		}
	}
	var guest, saved dto.RecommendationResponse
	call(http.MethodPost, "/guest/recommendations", `{"query":"космос","limit":2,"generate_explanations":true}`, &guest)
	if guest.HistoryID != nil || store.calls != 0 || guest.Mode != "retrieval_only" || len(guest.Items) != 2 ||
		!rag.request.DisableLLM || rag.request.GenerateExplanations == nil || *rag.request.GenerateExplanations {
		t.Fatalf("guest response = %+v, request = %+v, writes = %d", guest, rag.request, store.calls)
	}

	call(http.MethodPost, "/recommendations", `{"query":"космос","limit":2,"disable_llm":true,"generate_explanations":false}`, &saved)
	if uuid.Validate(guest.RecommendationID) != nil || uuid.Validate(saved.RecommendationID) != nil ||
		guest.RecommendationID == saved.RecommendationID || saved.RecommendationID != rag.request.RecommendationID {
		t.Fatal("missing, reused or mismatched recommendation ID")
	}
	expected := guest.StoredRecommendation
	expected.RecommendationID = saved.RecommendationID
	if saved.HistoryID == nil || *saved.HistoryID != store.id || store.calls != 1 || !rag.request.DisableLLM ||
		!reflect.DeepEqual(saved.StoredRecommendation, expected) {
		t.Fatalf("saved response = %+v, request = %+v, writes = %d", saved, rag.request, store.calls)
	}

	var reopened dto.HistoryEntryResponse
	call(http.MethodGet, "/history/"+saved.HistoryID.String(), "", &reopened)
	if reopened.HistoryID != store.id || reopened.Query != "космос" || !reflect.DeepEqual(reopened.Response, saved.StoredRecommendation) ||
		rag.calls != 2 || store.calls != 1 {
		t.Fatalf("history = %+v, searches = %d, writes = %d", reopened, rag.calls, store.calls)
	}
}
