from unittest.mock import create_autospec

import pytest
from pydantic import ValidationError

from movie_rag.config import SearchSettings
from movie_rag.models import Candidate, Movie, RecommendRequest
from movie_rag.recommender import Recommender
from movie_rag.retrieval import RetrievalPipeline, RetrievalResult


@pytest.mark.parametrize(
    ("minimum", "factor", "cap", "depths"),
    [
        (10, 2, 50, [10, 10, 20, 40, 50]),
        (30, 3, 1000, [30, 30, 30, 60, 150]),
        (70, 2, 70, [70] * 5),
        (150, 3, 150, [150] * 5),
        (150, 4, 200, [150, 150, 150, 150, 200]),
        (200, 4, 200, [200] * 5),
    ],
)
def test_dynamic_depth_and_short_catalog(minimum: int, factor: int, cap: int, depths: list[int]) -> None:
    settings = SearchSettings(min_candidates=minimum, candidate_multiplier=factor, max_candidates=cap)
    pipeline = create_autospec(RetrievalPipeline, instance=True)
    pipeline.search.return_value = RetrievalResult([Candidate(Movie(i, "x")) for i in (1, 2)], "hybrid")
    for count in (2, 75000):
        service = Recommender(pipeline, settings, movie_count=count)
        for limit, depth in zip([1, 5, 10, 20, 50], depths, strict=True):
            response = service.recommend(RecommendRequest("x", limit=limit, disable_llm=True))
            assert pipeline.search.call_args.kwargs["candidate_limit"] == min(depth, count)
            assert len(response.items) == min(2, limit)
            assert [w.code for w in response.warnings] == (["FEWER_RESULTS"] if limit > 2 else [])


@pytest.mark.parametrize(
    "limits",
    [dict(max_candidates=49), dict(min_candidates=51, max_candidates=50), dict(candidate_multiplier=0), dict(min_candidates=0)],
)
def test_invalid_depth(limits: dict[str, int]) -> None:
    with pytest.raises(ValidationError):
        SearchSettings(**limits)
