from pathlib import Path
from unittest.mock import Mock

import pytest
from qdrant_client import QdrantClient

from movie_rag.adapters.qdrant_store import QdrantStore
from movie_rag.adapters.storage import IndexPoint
from movie_rag.config import SearchSettings, load_config
from movie_rag.diagnostics import Diagnostics
from movie_rag.encoders.base import SparseVector, TextEncoder
from movie_rag.genres import GenreCandidate, parse_genres
from movie_rag.models import Candidate, Filters, Genre, Movie, RecommendRequest
from movie_rag.recommender import Recommender
from movie_rag.retrieval import RetrievalPipeline, RetrievalResult


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Комедию либо психологический детектив", ({35}, {9648})),
        ("комедийный детектив", ({35, 9648},)),
        ("историческую драму или боевик", ({36, 18}, {28})),
        ("хоррор-комедия", ({27, 35},)),
        ("триллер без слэшеров, комедий и драм", ({53},)),
        ("не хочу ужастик или боевик, а хочу фантастику", ({878},)),
        ("комедия -детектив", ({35},)),
        ("хочу комедию, ужасы не предлагать", ({35},)),
        ("«Детектив» без хорроров", ()),
        ("не только комедию, но и драму", ({35, 18},)),
        ("без драм, лучше детектив", ({9648},)),
    ],
)
def test_genre_groups(text, expected):
    assert parse_genres(text) == expected


@pytest.mark.parametrize("name", ["config.toml", "config.baseline.toml"])
def test_components_opt_in(name):
    settings = load_config(Path(__file__).resolve().parents[1] / name)
    assert not settings.search.query_preparer and not settings.search.genre_preferences


def movie(number, *genres, year=2010, rating=7.0):
    return Movie(number, str(number), year, [Genre(i, str(i)) for i in genres], rating)


@pytest.mark.integration
@pytest.mark.parametrize(("failed", "strategy"), [(None, "hybrid"), ("bm25", "transformer"), ("transformer", "bm25")])
@pytest.mark.parametrize("conflict", [True, False])
def test_filter_before_top_k_and_recover_missing_alternative(failed, strategy, conflict):
    movies = [
        movie(1, 18),
        movie(2, 9648, year=1999),
        movie(3, 9648, year=2011),
        movie(4, 9648, rating=6.9),
        movie(5, 35),
        movie(6, 35),
        movie(7, 9648, year=2000),
    ]
    client = QdrantClient(":memory:")
    try:
        store = QdrantStore(client, "genres")
        store.create(sparse=True, dimension=2)
        store.upsert([IndexPoint(m, SparseVector([1], [10.0 - m.movie_id]), [10.0 - m.movie_id, 1.0]) for m in movies], "test")
        sparse, dense = Mock(spec=TextEncoder), Mock(spec=TextEncoder)
        sparse.encode_query.return_value = SparseVector([1], [1.0])
        dense.encode_query.return_value = [1.0, 0.0]
        if failed:
            (sparse if failed == "bm25" else dense).encode_query.side_effect = RuntimeError("offline")
        service = Recommender(
            RetrievalPipeline(sparse, dense, store),
            SearchSettings(genre_preferences=True),
            movie_count=len(movies),
            query_preparer=lambda _: "комедия или детектив",
        )
        filters = Filters([35] if conflict else [35, 9648], 2000, 2010, 7.0)
        trace = Diagnostics()
        response = service.recommend(RecommendRequest("исходный текст", 2, filters, candidate_limit=2), diagnostics=trace)
        assert [item.movie.movie_id for item in response.items] == ([5, 6] if conflict else [5, 7])
        assert response.strategy_used == strategy
        assert [w.code for w in response.warnings] == (["RETRIEVAL_DEGRADED"] if failed else [])
        assert len(trace.candidates) == 2
        second = trace.candidates[1]
        assert isinstance(second, GenreCandidate)
        assert second.matched_genres == ({35} if conflict else {9648})
        assert second.supplemental_genre == (None if conflict else 9648)
        assert filters.genre_ids == ([35] if conflict else [35, 9648])
    finally:
        client.close()


@pytest.mark.parametrize(
    ("enabled", "query", "expected"),
    [
        (False, "комедия и детектив", [1, 2, 3]),
        (True, "про отпуск", [1, 2, 3]),
        (True, "комедия и детектив", [3, 2, 1]),
    ],
)
def test_preference_preserves_other_cards_and_raw_scores(enabled, query, expected):
    pipeline = Mock(spec=RetrievalPipeline)
    cards = [movie(1, 18), movie(2, 35), movie(3, 35, 9648)]
    pipeline.search.return_value = RetrievalResult([Candidate(m, bm25_rank=m.movie_id) for m in cards], "bm25")
    trace = Diagnostics()
    service = Recommender(pipeline, SearchSettings(genre_preferences=enabled), movie_count=3)
    result = service.recommend(RecommendRequest(query, 3), diagnostics=trace)
    assert [item.movie.movie_id for item in result.items] == expected
    assert [item.bm25_rank for item in trace.candidates] == expected
    pipeline.search.assert_called_once()


def test_failed_supplement_retains_original_candidates_and_signals_failure():
    pipeline = Mock(spec=RetrievalPipeline)
    pool = [Candidate(movie(1, 35)), Candidate(movie(2, 35))]
    pipeline.search.side_effect = [RetrievalResult(pool, "hybrid"), RuntimeError("offline")]
    service = Recommender(pipeline, SearchSettings(genre_preferences=True), movie_count=3)
    result = service.recommend(RecommendRequest("комедия или детектив", 2))
    assert [item.movie.movie_id for item in result.items] == [1, 2]
    assert [warning.code for warning in result.warnings] == ["RETRIEVAL_DEGRADED"]


def test_alternative_from_tail_and_combined_card():
    pipeline = Mock(spec=RetrievalPipeline)
    pool = [Candidate(movie(1, 35)), Candidate(movie(2, 35)), Candidate(movie(3, 35, 9648))]
    pipeline.search.return_value = RetrievalResult(pool, "hybrid")
    service = Recommender(pipeline, SearchSettings(genre_preferences=True), movie_count=3)
    result = service.recommend(RecommendRequest("комедия или детектив", 2))
    assert [item.movie.movie_id for item in result.items] == [1, 3]
    pipeline.search.assert_called_once()
