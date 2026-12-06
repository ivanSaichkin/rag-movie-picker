package postgres

import (
	"github.com/jackc/pgx/v5/pgxpool"
	"github.com/prometheus/client_golang/prometheus"
)

// poolCollector exposes the current pgx pool state as gauges. It reads
// pool.Stat() on scrape, so it never keeps a second source of truth.
type poolCollector struct {
	pool *pgxpool.Pool
	desc *prometheus.Desc
}

func (c *poolCollector) Describe(ch chan<- *prometheus.Desc) {
	ch <- c.desc
}

func (c *poolCollector) Collect(ch chan<- prometheus.Metric) {
	stat := c.pool.Stat()
	states := map[string]float64{
		"acquired": float64(stat.AcquiredConns()),
		"idle":     float64(stat.IdleConns()),
		"total":    float64(stat.TotalConns()),
		"max":      float64(stat.MaxConns()),
	}
	for state, value := range states {
		ch <- prometheus.MustNewConstMetric(c.desc, prometheus.GaugeValue, value, state)
	}
}

// RegisterPoolMetrics adds the PostgreSQL pool gauges to the registry.
func RegisterPoolMetrics(registry *prometheus.Registry, pool *pgxpool.Pool) error {
	return registry.Register(&poolCollector{
		pool: pool,
		desc: prometheus.NewDesc(
			"movie_picker_db_pool_connections",
			"Current PostgreSQL pool connections by state.",
			[]string{"state"},
			nil,
		),
	})
}
