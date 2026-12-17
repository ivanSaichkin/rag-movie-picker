package models

import (
	"time"

	"github.com/google/uuid"
)

// SearchEventStatus is the outcome of a recommendation request.
type SearchEventStatus string

const (
	SearchEventStatusOK    SearchEventStatus = "ok"
	SearchEventStatusError SearchEventStatus = "error"
)

// SearchEventSource distinguishes anonymous and authenticated recommendations.
type SearchEventSource string

const (
	SearchEventSourceGuest         SearchEventSource = "guest"
	SearchEventSourceAuthenticated SearchEventSource = "authenticated"
)

// SearchEventItem is the compact result entry kept for analytics. It omits
// overview and explanation so that search_events stays a summary, not a copy
// of search_history.
type SearchEventItem struct {
	MovieID int64  `json:"movie_id"`
	Title   string `json:"title"`
	Rank    int    `json:"rank"`
}

// SearchEvent is one append-only analytics record for a recommendation
// request. Query is the user-facing query; QueryNorm is the grouping key for
// top-query statistics.
type SearchEvent struct {
	ID                uuid.UUID
	RequestID         string
	UserID            *uuid.UUID
	CreatedAt         time.Time
	Query             string
	QueryNorm         string
	Filters           Filters
	StrategyRequested string
	StrategyUsed      string
	Mode              string
	LimitRequested    *int
	ResultCount       int
	ResultItems       []SearchEventItem
	Warnings          []string
	Status            SearchEventStatus
	ErrorCode         string
	LatencyMS         int
	RAGDurationMS     *int
	HistoryID         *uuid.UUID
	Source            SearchEventSource
}
