// Command depthbench measures guest handler latency against a temporary local RAG.
package main

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"log"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"os"
	"strconv"
	"time"

	"github.com/gin-gonic/gin"
	"google.golang.org/grpc"
	"google.golang.org/grpc/credentials/insecure"

	"github.com/ivanSaichkin/rag-movie-picker/backend/internal/infrastructure/adapters/cache"
	"github.com/ivanSaichkin/rag-movie-picker/backend/internal/infrastructure/clients/ragclient"
	"github.com/ivanSaichkin/rag-movie-picker/backend/internal/infrastructure/services/catalog"
	"github.com/ivanSaichkin/rag-movie-picker/backend/internal/infrastructure/services/recommendation"
	"github.com/ivanSaichkin/rag-movie-picker/backend/internal/interfaces/http/handlers"
	ragv1 "github.com/ivanSaichkin/rag-movie-picker/pkg/ragapi/rag/v1"
)

type sample struct {
	Status       int
	Milliseconds float64
	Body         json.RawMessage
}

func main() {
	if len(os.Args) != 2 {
		log.Fatal("expected local RAG port")
	}
	port, err := strconv.ParseUint(os.Args[1], 10, 16)
	if err != nil || port == 0 {
		log.Fatal("invalid port")
	}
	if err := run(context.Background(), port); err != nil {
		log.Fatal(err)
	}
}

func run(ctx context.Context, port uint64) error {
	conn, err := grpc.NewClient(fmt.Sprintf("127.0.0.1:%d", port), grpc.WithTransportCredentials(insecure.NewCredentials()))
	if err != nil {
		return err
	}
	defer func() {
		if err := conn.Close(); err != nil {
			log.Print(err)
		}
	}()
	client := ragclient.NewRAGClient(ragv1.NewRagServiceClient(conn), 30*time.Second)
	cat := catalog.NewService(client, cache.NewInMemoryCache(), slog.Default())
	service := recommendation.NewService(cat, client, nil, nil, slog.Default())
	gin.SetMode(gin.ReleaseMode)
	engine := gin.New()
	engine.POST("/guest", handlers.NewRecommendationHandler(service).RecommendGuest)
	input := bufio.NewScanner(os.Stdin)
	output := json.NewEncoder(os.Stdout)
	for input.Scan() {
		req := httptest.NewRequestWithContext(ctx, http.MethodPost, "/guest", bytes.NewReader(input.Bytes()))
		req.Header.Set("Content-Type", "application/json")
		response := httptest.NewRecorder()
		start := time.Now()
		engine.ServeHTTP(response, req)
		elapsed := time.Since(start)
		if err := output.Encode(sample{response.Code, float64(elapsed) / float64(time.Millisecond), response.Body.Bytes()}); err != nil {
			return err
		}
	}
	return input.Err()
}
