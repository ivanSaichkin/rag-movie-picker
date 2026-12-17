import csv
import json
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from movie_rag.models import Genre, Movie


@dataclass
class Document:
    movie: Movie
    text: str


def load_documents(path: Path) -> list[Document]:
    documents = []
    seen = set()
    with path.open(encoding="utf-8-sig", newline="") as stream:
        for row in csv.DictReader(stream):
            document = _parse_row(row)
            movie = document.movie
            if not movie.title or movie.movie_id <= 0 or movie.movie_id in seen:
                raise ValueError(f"Missing title or invalid/duplicate movie ID {movie.movie_id}")
            seen.add(movie.movie_id)
            documents.append(document)
    if not documents:
        raise ValueError("Empty movie dataset")
    return documents


def _parse_row(row: dict[str, str]) -> Document:
    votes = int(row.get("vote_count") or 0)
    release = row.get("release_date")
    movie = Movie(
        movie_id=int(row["id"]),
        title=row["title"].strip(),
        overview=(row.get("overview") or "").strip(),
        genres=[Genre(**genre) for genre in json.loads(row.get("genres") or "[]")],
        year=date.fromisoformat(release).year if release else None,
        rating=float(row["vote_average"]) if votes and row.get("vote_average") else None,
        vote_count=votes,
    )
    titles = dict.fromkeys([movie.title, (row.get("original_title") or "").strip()])
    genres = ", ".join(genre.name for genre in movie.genres)
    keywords = ", ".join(item["name"] for item in json.loads(row.get("keywords") or "[]"))
    text = ". ".join(part for part in (*titles, movie.overview, genres, keywords) if part)
    return Document(movie, text)
