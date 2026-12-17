package models

import (
	"context"

	"github.com/google/uuid"
)

// ListRequest carries optional request-scoped metadata across the list service.
type ListRequest struct {
	ID               uuid.UUID
	RecommendationID *uuid.UUID
}

type listRequestKey struct{}

// WithListRequest attaches the list operation's request and recommendation IDs to ctx.
func WithListRequest(ctx context.Context, request ListRequest) context.Context {
	return context.WithValue(ctx, listRequestKey{}, request)
}

// ListRequestFrom returns the operation metadata and generates a missing request ID.
func ListRequestFrom(ctx context.Context) ListRequest {
	r, _ := ctx.Value(listRequestKey{}).(ListRequest)
	if r.ID == uuid.Nil {
		r.ID = uuid.New()
	}
	return r
}
