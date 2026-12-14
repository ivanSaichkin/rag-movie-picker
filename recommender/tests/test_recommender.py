from pathlib import Path
from unittest.mock import create_autospec

import pytest

from movie_rag.config import SearchSettings, load_config
from movie_rag.models import Candidate, Filters, Movie, Recommendation, RecommendRequest, Warning
from movie_rag.recommender import Recommender
from movie_rag.retrieval import RetrievalPipeline, RetrievalResult

SERVICE_DIR = Path(__file__).resolve().parents[1]


@pytest.fixture
def pipeline():
    return create_autospec(RetrievalPipeline, instance=True)


def test_applies_config_and_returns_top_movies_in_search_order(pipeline):
    settings = SearchSettings(default_strategy="transformer", default_results=2, candidate_multiplier=4, min_candidates=3)
    service = Recommender(pipeline, settings, movie_count=100)
    movies = [Movie(i, str(i)) for i in [3, 1, 2]]
    pipeline.search.return_value = RetrievalResult([Candidate(movie) for movie in movies], "transformer")
    filters = Filters(year_from=2010)

    response = service.recommend(RecommendRequest("  космос  ", filters=filters, generate_explanations=True))

    pipeline.search.assert_called_once_with("космос", filters=filters, candidate_limit=8, strategy="transformer")
    assert response.mode == "retrieval_only"
    assert response.items == [Recommendation(movies[0]), Recommendation(movies[1])]
    assert response.has_matches is None and response.explanation is None
    assert response.warnings == []


def test_preserves_degraded_strategy_and_adds_warning_for_short_result(pipeline):
    settings = load_config(SERVICE_DIR / "config.toml").search
    service = Recommender(pipeline, settings, movie_count=100)
    degraded = Warning("RETRIEVAL_DEGRADED", "E5 недоступен")
    result = RetrievalResult([Candidate(Movie(1, "A"))], "bm25", [degraded])
    pipeline.search.return_value = result
    response = service.recommend(RecommendRequest("a", limit=2, candidate_limit=5, strategy="hybrid", disable_llm=True))
    pipeline.search.assert_called_once_with("a", filters=Filters(), candidate_limit=5, strategy="hybrid")
    assert response.strategy_used == "bm25" and response.mode == "retrieval_only"
    assert response.warnings[0] == degraded and response.warnings[1].code == "FEWER_RESULTS"
    assert result.warnings == [degraded]


def test_empty_response_from_standalone_config(pipeline):
    settings = load_config(SERVICE_DIR / "config.bm25.toml").search
    service = Recommender(pipeline, settings, movie_count=3)
    pipeline.search.return_value = RetrievalResult([], "bm25")
    response = service.recommend(RecommendRequest("a"))
    pipeline.search.assert_called_once_with("a", filters=Filters(), candidate_limit=3, strategy="bm25")
    assert response.mode == "empty" and response.items == [] and response.has_matches is False
    assert response.explanation and [warning.code for warning in response.warnings] == ["NO_MATCHES"]


def test_derived_candidate_limit_is_capped_and_search_error_propagates(pipeline):
    service = Recommender(pipeline, SearchSettings(max_candidates=60), movie_count=100)
    pipeline.search.side_effect = RuntimeError("Both retrieval branches failed")
    with pytest.raises(RuntimeError, match="Both retrieval branches failed"):
        service.recommend(RecommendRequest("a", limit=30))
    pipeline.search.assert_called_once_with("a", filters=Filters(), candidate_limit=60, strategy="hybrid")


@pytest.mark.parametrize(
    "request_data",
    [
        RecommendRequest("  "),
        RecommendRequest("x" * 1001),
        RecommendRequest("a", limit=0),
        RecommendRequest("a", limit=51),
        RecommendRequest("a", candidate_limit=9),
        RecommendRequest("a", candidate_limit=1001),
        RecommendRequest("a", strategy="dense"),
    ],
)
def test_invalid_request_fails_before_search(request_data, pipeline):
    with pytest.raises(ValueError):
        Recommender(pipeline, SearchSettings(), movie_count=100).recommend(request_data)
    pipeline.search.assert_not_called()
