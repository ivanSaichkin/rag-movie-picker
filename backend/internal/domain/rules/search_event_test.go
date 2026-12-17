package rules_test

import (
	"testing"

	"github.com/ivanSaichkin/rag-movie-picker/backend/internal/domain/rules"
)

func TestNormalizeQueryForStats(t *testing.T) {
	cases := map[string]string{
		"  Космос   и   звёзды ": "космос и звёзды",
		"Matrix":                 "matrix",
		"  один\tзапрос  ":       "один запрос",
	}
	for input, want := range cases {
		if got := rules.NormalizeQueryForStats(input); got != want {
			t.Fatalf("NormalizeQueryForStats(%q) = %q, want %q", input, got, want)
		}
	}
}
