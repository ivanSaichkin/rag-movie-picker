// Package posters indexes the local TMDB poster export by movie ID.
package posters

import (
	"errors"
	"fmt"
	"io/fs"
	"os"
	"regexp"
	"strconv"
)

var filename = regexp.MustCompile(`^([1-9][0-9]*)_(ru|en)_[a-zA-Z0-9]+\.jpg$`)

type covers struct {
	russian string
	english string
}

// Store holds filenames only. Image bytes are read on demand.
type Store struct {
	dir    string
	movies map[int64]covers
}

// New scans a single directory once, before the HTTP server starts.
func New(dir string) (*Store, error) {
	store := &Store{dir: dir}
	if dir == "" {
		return store, nil
	}
	entries, err := os.ReadDir(dir)
	if err != nil {
		return nil, fmt.Errorf("read poster directory: %w", err)
	}
	store.movies = make(map[int64]covers)
	for _, entry := range entries {
		if !entry.Type().IsRegular() {
			continue
		}
		parts := filename.FindStringSubmatch(entry.Name())
		if parts == nil {
			continue
		}
		id, err := strconv.ParseInt(parts[1], 10, 64)
		if err != nil {
			continue
		}
		pair := store.movies[id]
		if parts[2] == "ru" {
			pair.russian = entry.Name()
		} else {
			pair.english = entry.Name()
		}
		store.movies[id] = pair
	}
	return store, nil
}

// Open prefers Russian artwork, including when files change after startup.
func (s *Store) Open(movieID int64) (*os.File, error) {
	pair := s.movies[movieID]
	for _, name := range []string{pair.russian, pair.english} {
		if name == "" {
			continue
		}
		file, err := os.OpenInRoot(s.dir, name)
		if errors.Is(err, fs.ErrNotExist) {
			continue
		}
		if err != nil {
			return nil, fmt.Errorf("open movie poster: %w", err)
		}
		return file, nil
	}
	return nil, fs.ErrNotExist
}
