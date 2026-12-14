"""Run only with TestMovieEventsBrowser's synthetic CSV and the recommender venv."""

import csv
import sys
from pathlib import Path

from movie_rag.adapters.impressions import ImpressionJournal
from movie_rag.diagnostics import Diagnostics
from movie_rag.models import Candidate, Movie, RecommendRequest


def generate(events: Path, path: Path) -> None:
    with events.open(encoding="utf8", newline="") as stream:
        ids = {row["recommendation_id"] for row in csv.DictReader(stream)} - {""}
    assert len(ids) == 2
    journal = ImpressionJournal(path, max_bytes=1)
    for key in sorted(ids):
        candidates = [
            Candidate(Movie(i, "synthetic"), bm25_rank=n, bm25_score=3 - n)
            for n, i in enumerate((603, 604), 1)
        ]
        journal.record(
            key,
            RecommendRequest("synthetic"),
            Diagnostics(candidates=candidates),
            mode="retrieval_only",
            strategy="bm25",
            movie_ids=[603, 604],
        )


if __name__ == "__main__":
    generate(Path(sys.argv[1]), Path(sys.argv[2]))
