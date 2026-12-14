package rules

import "github.com/ivanSaichkin/rag-movie-picker/backend/internal/domain/models"

// ListActions compares the locked state with the requested replacement.
// Empty status means that the list entry is absent.
func ListActions(before, after models.UserMovieUpdate) []string {
	actions := []string{}
	if after.Status == "" {
		if before.Status != "" {
			actions = append(actions, "remove")
		}
		return actions
	}
	if before.Status != after.Status {
		if after.Status == models.UserMovieWatched {
			actions = append(actions, "watched")
		} else {
			actions = append(actions, "add")
		}
	}
	switch {
	case after.Liked == nil && before.Liked != nil:
		actions = append(actions, "clear_rating")
	case after.Liked == nil:
	case before.Liked != nil && *before.Liked != *after.Liked:
		actions = append(actions, "change_rating")
	case before.Liked == nil:
		if *after.Liked {
			actions = append(actions, "like")
		} else {
			actions = append(actions, "dislike")
		}
	}
	return actions
}
