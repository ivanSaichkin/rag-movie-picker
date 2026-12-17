package handlers_test

import (
	"bytes"
	"image"
	"image/color"
	"image/jpeg"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"testing"

	"github.com/gin-gonic/gin"

	"github.com/ivanSaichkin/rag-movie-picker/backend/internal/infrastructure/adapters/posters"
	"github.com/ivanSaichkin/rag-movie-picker/backend/internal/interfaces/http/handlers"
)

func TestPosterSelection(t *testing.T) {
	dir := t.TempDir()
	write := func(name string, shade uint8) []byte {
		t.Helper()
		var data bytes.Buffer
		img := image.NewGray(image.Rect(0, 0, 1, 1))
		img.SetGray(0, 0, color.Gray{Y: shade})
		if err := jpeg.Encode(&data, img, nil); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(filepath.Join(dir, name), data.Bytes(), 0600); err != nil {
			t.Fatal(err)
		}
		return data.Bytes()
	}
	ru := write("123_ru_cover.jpg", 55)
	en := write("123_en_cover.jpg", 200)
	write("124_en_only.jpg", 200)
	write("125_fr_other.jpg", 255)
	write("126_ru_cover.jpg", 55)
	write("126_en_cover.jpg", 200)
	store, err := posters.New(dir)
	if err != nil {
		t.Fatal(err)
	}
	if err := os.Remove(filepath.Join(dir, "126_ru_cover.jpg")); err != nil {
		t.Fatal(err)
	}
	engine := gin.New()
	engine.GET("/posters/:movie_id", handlers.NewPosterHandler(store).Get)
	for _, tc := range []struct {
		id   string
		code int
		body []byte
	}{
		{"123", 200, ru}, {"124", 200, en}, {"125", 204, nil}, {"126", 200, en}, {"999", 204, nil},
		{"0", 422, nil}, {"-1", 422, nil}, {"123_en_cover.jpg", 422, nil},
	} {
		t.Run(tc.id, func(t *testing.T) {
			response := httptest.NewRecorder()
			req := httptest.NewRequestWithContext(t.Context(), http.MethodGet, "/posters/"+tc.id, nil)
			engine.ServeHTTP(response, req)
			if response.Code != tc.code {
				t.Fatalf("status = %d, want %d", response.Code, tc.code)
			}
			if tc.code == 200 && (response.Header().Get("Content-Type") != "image/jpeg" || !bytes.Equal(response.Body.Bytes(), tc.body)) {
				t.Fatal("unexpected image")
			}
			if tc.code == 204 && response.Body.Len() != 0 {
				t.Fatal("expected no poster")
			}
		})
	}
}
