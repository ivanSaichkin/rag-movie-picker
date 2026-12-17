package rules

import "strings"

// NormalizeQueryForStats builds a stable grouping key for search analytics.
// It keeps the query meaning intact and only normalizes case and whitespace.
func NormalizeQueryForStats(raw string) string {
	return strings.ToLower(strings.Join(strings.Fields(raw), " "))
}
