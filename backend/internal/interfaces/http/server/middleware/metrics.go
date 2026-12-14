package middleware

import (
	"net/http"
	"strconv"
	"time"

	"github.com/gin-gonic/gin"

	platformmetrics "github.com/ivanSaichkin/rag-movie-picker/backend/internal/platform/metrics"
)

// Metrics records request count, latency, in-flight requests and response size.
// The route label is the registered Gin pattern, not the raw URL, so IDs do not
// create unbounded label cardinality.
func Metrics(metrics *platformmetrics.Metrics) gin.HandlerFunc {
	return func(c *gin.Context) {
		start := time.Now()
		metrics.HTTPInFlight.Inc()
		defer func() {
			metrics.HTTPInFlight.Dec()

			route := c.FullPath()
			if route == "" {
				route = "unmatched"
			}
			method := methodLabel(c.Request.Method)
			status := strconv.Itoa(c.Writer.Status())
			metrics.HTTPRequests.WithLabelValues(method, route, status).Inc()
			metrics.HTTPDuration.WithLabelValues(method, route).Observe(time.Since(start).Seconds())

			size := c.Writer.Size()
			if size < 0 {
				size = 0
			}
			metrics.HTTPResponseSize.WithLabelValues(method, route).Observe(float64(size))
		}()

		c.Next()
	}
}

// methodLabel bounds the method label to known HTTP methods. Arbitrary methods
// are valid HTTP tokens and would otherwise create permanent metric series.
func methodLabel(method string) string {
	switch method {
	case http.MethodGet,
		http.MethodHead,
		http.MethodPost,
		http.MethodPut,
		http.MethodPatch,
		http.MethodDelete,
		http.MethodConnect,
		http.MethodOptions,
		http.MethodTrace:
		return method
	default:
		return "OTHER"
	}
}
