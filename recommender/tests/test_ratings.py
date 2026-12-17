import hashlib
from math import log1p
from pathlib import Path

import pytest
from pydantic import ValidationError

from movie_rag.config import SearchSettings
from movie_rag.diagnostics import Diagnostics
from movie_rag.models import Candidate, Movie
from movie_rag.ranking.ratings import CatalogStats, Popularity, Quality, rating_features
from movie_rag.ranking.weighted import rerank


def candidate(number: int, rating: float | None, votes: int) -> Candidate:
    return Candidate(Movie(number, "Film", rating=rating, vote_count=votes), rrf_score=0.1)


@pytest.fixture
def catalog(tmp_path: Path) -> tuple[Path, str]:
    path = tmp_path / "ratings.csv"
    path.write_bytes(b"vote_average,vote_count\n10,0\n4,1\n8,999\n,10\n")
    return path, hashlib.sha256(path.read_bytes()).hexdigest()


def test_catalog(catalog: tuple[Path, str]) -> None:
    assert CatalogStats.from_csv(*catalog) == CatalogStats(6, 999)
    with pytest.raises(ValueError, match="does not match"):
        CatalogStats.from_csv(catalog[0], "wrong")
    catalog[0].write_bytes(b"vote_average,vote_count\n,0\n")
    assert CatalogStats.from_csv(catalog[0], hashlib.sha256(catalog[0].read_bytes()).hexdigest()) == CatalogStats(5, 0)


def test_quality_limits() -> None:
    quality = Quality(1, 6, 100)
    for rating, votes in [(None, 1), (10, 0), (8, -1), (float("nan"), 20), (11, 20)]:
        assert quality.score(candidate(1, rating, votes).movie) == 0.6
    assert quality.score(candidate(1, 0, 100).movie) == 0.3
    assert quality.score(candidate(1, 10, 10**15).movie) == pytest.approx(1)
    assert Popularity(1, 0)("хит", [candidate(1, None, 0)]).values == {1: 0}


@pytest.mark.parametrize(
    ("query", "weight"),
    [
        ("ХИТЫ", 1),
        ("популярный триллер про вулкан", 0.25),
        ("малоизвестное кино", -1),
        ("не популярные фильмы", -1),
        ("без блокбастеров", -1),
        ("малоизвестный фильм об океане", -0.25),
        ("кино про неизвестную планету", 0),
        ("архитектура", 0),
    ],
)
def test_intent(query: str, weight: float) -> None:
    assert Popularity(1, 999)(query, []).weight == weight


@pytest.mark.parametrize(
    ("quality", "popularity", "query", "expected"),
    [
        (0.2, 0, "малоизвестные фильмы", [2, 1]),
        (0, 0.15, "хиты", [2, 1]),
        (0, 0.15, "малоизвестные фильмы", [1, 2]),
        (0, 0.15, "драма", [1, 2]),
        (0.2, 0.15, "малоизвестные фильмы", [1, 2]),
    ],
)
def test_order_and_trace(catalog: tuple[Path, str], quality: float, popularity: float, query: str, expected: list[int]) -> None:
    settings = SearchSettings(rerank=True, quality_weight=quality, popularity_weight=popularity)
    pool = [candidate(1, 10, 1), candidate(2, 8, 999)]
    diagnostics = Diagnostics()
    ranked = rerank(pool, query, (), 2, settings, rating_features(settings, *catalog), diagnostics)
    assert [item.movie.movie_id for item in ranked] == expected
    assert pool[0].movie.rating == 10
    trace = diagnostics.ranking
    assert trace is not None
    assert ("quality" in trace.weights) == bool(quality)
    assert ("popularity" in trace.weights) == bool(popularity)
    for row in trace.pool:
        f = row.features
        votes = f["vote_count"]
        if quality:
            assert f["quality"] == pytest.approx(
                (votes * f["rating"] + f["prior_votes"] * f["catalog_mean"]) / (votes + f["prior_votes"]) / 10
            )
        if popularity:
            assert f["popularity"] == pytest.approx(log1p(votes) / log1p(f["max_votes"]))
        assert row.final_score == pytest.approx(sum(v * trace.weights[k] for k, v in f.items()))


@pytest.mark.parametrize("invalid", [{"quality_weight": -1}, {"popularity_weight": float("inf")}, {"quality_prior_votes": 0}])
def test_invalid_parameters(invalid: dict[str, float]) -> None:
    with pytest.raises(ValidationError):
        SearchSettings.model_validate(invalid)
