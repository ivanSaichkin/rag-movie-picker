package rules_test

import (
	"slices"
	"testing"

	"github.com/ivanSaichkin/rag-movie-picker/backend/internal/domain/models"
	"github.com/ivanSaichkin/rag-movie-picker/backend/internal/domain/rules"
)

func TestListActions(t *testing.T) {
	absent := models.UserMovieUpdate{}
	wanted := models.UserMovieUpdate{Status: models.UserMovieWantToWatch}
	watched := models.UserMovieUpdate{Status: models.UserMovieWatched}
	liked := models.UserMovieUpdate{Status: models.UserMovieWatched, Liked: boolPointer(true)}
	disliked := models.UserMovieUpdate{Status: models.UserMovieWatched, Liked: boolPointer(false)}
	for _, tc := range []struct {
		before, after models.UserMovieUpdate
		want          []string
	}{
		{absent, wanted, []string{"add"}},
		{wanted, liked, []string{"watched", "like"}},
		{watched, disliked, []string{"dislike"}},
		{liked, disliked, []string{"change_rating"}},
		{disliked, watched, []string{"clear_rating"}},
		{liked, wanted, []string{"add", "clear_rating"}},
		{disliked, absent, []string{"remove"}},
		{liked, liked, nil},
		{absent, absent, nil},
	} {
		if got := rules.ListActions(tc.before, tc.after); !slices.Equal(got, tc.want) {
			t.Errorf("got %v, want %v", got, tc.want)
		}
	}
}
