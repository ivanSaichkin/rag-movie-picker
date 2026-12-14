from pathlib import Path
from unittest.mock import Mock

import pytest

from movie_rag.adapters.storage import SearchStore
from movie_rag.config import SearchSettings, load_config
from movie_rag.encoders.base import TextEncoder
from movie_rag.models import Candidate, Filters, Movie, SearchHit
from movie_rag.ranking.rrf import fuse_rrf
from movie_rag.retrieval import RetrievalPipeline, RetrievalResult


def test_weighted_rrf_preserves_first_hits_and_original_positions() -> None:
    shared, sparse, dense = (Movie(i, str(i)) for i in (1, 2, 3))
    bm25 = [SearchHit(shared, 12), SearchHit(shared, 8), SearchHit(sparse, 5)]
    e5 = [SearchHit(dense, 0.9), SearchHit(shared, 0.8), SearchHit(shared, 0.6)]
    assert fuse_rrf(bm25, e5, limit=4, k=2, bm25_weight=2, e5_weight=1) == [
        Candidate(shared, 1, 12, 2, 0.8, 2 / 3 + 1 / 4),
        Candidate(sparse, bm25_rank=3, bm25_score=5, rrf_score=2 / 5),
        Candidate(dense, e5_rank=1, e5_score=0.9, rrf_score=1 / 3),
    ]


def test_baseline_matches_default_and_resolves_ties_before_limit() -> None:
    settings = load_config(Path(__file__).resolve().parents[1] / "config.baseline.toml").search
    a, b = Movie(10, "A"), Movie(20, "B")
    sparse, dense = [SearchHit(b, 99)], [SearchHit(a, 0.4)]
    baseline = fuse_rrf(
        sparse, dense, limit=1, k=settings.rrf_k, bm25_weight=settings.rrf_bm25_weight, e5_weight=settings.rrf_e5_weight
    )
    assert baseline == fuse_rrf(sparse, dense, limit=1) == [Candidate(a, e5_rank=1, e5_score=0.4, rrf_score=1 / 61)]


def test_weights_change_hybrid_top_hit_without_changing_single_branch_or_fallback() -> None:
    a, b = Movie(10, "A"), Movie(20, "B")
    store = Mock(spec=SearchStore)
    store.search_sparse.return_value = [SearchHit(a, 99)]
    store.search_dense.return_value = [SearchHit(b, 0.4)]
    encoder = Mock(spec=TextEncoder)
    pipeline = RetrievalPipeline(encoder, encoder, store, rrf_k=3, bm25_weight=0.5, e5_weight=2)
    filters = Filters(year_from=1990)
    result = pipeline.search("ocean", filters=filters, candidate_limit=1, strategy="hybrid")
    assert result == RetrievalResult([Candidate(b, e5_rank=1, e5_score=0.4, rrf_score=2 / 4)], "hybrid")
    for search in (store.search_sparse, store.search_dense):
        search.assert_called_once_with(encoder.encode_query.return_value, filters=filters, limit=1)

    single = pipeline.search("ocean", filters=filters, candidate_limit=1, strategy="bm25")
    assert single == RetrievalResult([Candidate(a, bm25_rank=1, bm25_score=99)], "bm25")
    store.search_dense.side_effect = OSError()
    fallback = pipeline.search("ocean", filters=filters, candidate_limit=1, strategy="hybrid")
    assert fallback.candidates == single.candidates and fallback.strategy_used == "bm25"
    assert [warning.code for warning in fallback.warnings] == ["RETRIEVAL_DEGRADED"]
    store.search_dense.side_effect = None
    store.search_sparse.return_value = store.search_dense.return_value = []
    assert pipeline.search("ocean", filters=filters, candidate_limit=1, strategy="hybrid") == RetrievalResult([], "hybrid")


@pytest.mark.parametrize("field", ["rrf_bm25_weight", "rrf_e5_weight", "rrf_k"])
@pytest.mark.parametrize("value", [0, -1, float("inf"), float("nan"), True, "1"])
def test_invalid_settings_rejected(field: str, value: object) -> None:
    with pytest.raises(ValueError, match=field):
        SearchSettings.model_validate({field: value})


def test_invalid_direct_parameters_rejected() -> None:
    with pytest.raises(ValueError):
        RetrievalPipeline(None, None, Mock(spec=SearchStore), bm25_weight=-1)
    with pytest.raises(ValueError):
        fuse_rrf([], [], limit=1, e5_weight=float("nan"))
    with pytest.raises(ValueError):
        fuse_rrf([], [], limit=1, k=0)
