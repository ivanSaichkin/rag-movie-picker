from unittest.mock import Mock

import pytest
from httpx import ConnectError
from qdrant_client.http.exceptions import ResponseHandlingException

from movie_rag.adapters.qdrant_store import QdrantStore
from movie_rag.adapters.storage import SearchStore
from movie_rag.encoders.base import SparseVector, TextEncoder
from movie_rag.models import Candidate, Filters, Movie, SearchHit
from movie_rag.ranking.rrf import fuse_rrf
from movie_rag.retrieval import RetrievalPipeline, RetrievalResult


def test_hybrid_search_preserves_scores_and_ranks():
    first, shared, third = (Movie(i, str(i)) for i in (1, 2, 3))
    sparse, dense, store = Mock(spec=TextEncoder), Mock(spec=TextEncoder), Mock(spec=SearchStore)
    sparse.encode_query.return_value = SparseVector([10], [2.0])
    dense.encode_query.return_value = [0.5]
    store.search_sparse.return_value = [SearchHit(first, 100), SearchHit(shared, 20)]
    store.search_dense.return_value = [SearchHit(shared, 0.9), SearchHit(third, 0.8)]
    filters = Filters(year_from=2000)
    result = RetrievalPipeline(sparse, dense, store, rrf_k=10).search(
        "космос", filters=filters, candidate_limit=2, strategy="hybrid"
    )

    for encoder in (sparse, dense):
        encoder.encode_query.assert_called_once_with("космос")
    store.search_sparse.assert_called_once_with(sparse.encode_query.return_value, filters=filters, limit=2)
    store.search_dense.assert_called_once_with(dense.encode_query.return_value, filters=filters, limit=2)
    assert result == RetrievalResult(
        [Candidate(shared, 2, 20, 1, 0.9, 1 / 12 + 1 / 11), Candidate(first, bm25_rank=1, bm25_score=100, rrf_score=1 / 11)],
        "hybrid",
    )


def test_rrf_merges_shared_movies_and_breaks_ties_by_id():
    first, second = Movie(1, "A"), Movie(2, "B")
    sparse_hits = [SearchHit(second, 9), SearchHit(first, 5)]
    dense_hits = [SearchHit(first, 0.8), SearchHit(second, 0.7)]
    candidates = fuse_rrf(sparse_hits, dense_hits, limit=4)
    tied_score = 1 / 61 + 1 / 62
    assert candidates == [
        Candidate(first, bm25_rank=2, bm25_score=5, e5_rank=1, e5_score=0.8, rrf_score=tied_score),
        Candidate(second, bm25_rank=1, bm25_score=9, e5_rank=2, e5_score=0.7, rrf_score=tied_score),
    ]


@pytest.mark.parametrize("strategy", ["bm25", "transformer"])
def test_single_strategy_uses_only_its_branch(strategy):
    movie, store = Movie(1, "A"), Mock(spec=SearchStore)
    store.search_sparse.return_value = store.search_dense.return_value = [SearchHit(movie, 0.5)]
    encoder = Mock(spec=TextEncoder)
    if strategy == "bm25":
        pipeline = RetrievalPipeline(encoder, None, store)
        expected = Candidate(movie, bm25_rank=1, bm25_score=0.5)
    else:
        pipeline = RetrievalPipeline(None, encoder, store)
        expected = Candidate(movie, e5_rank=1, e5_score=0.5)
    assert pipeline.search("a", filters=Filters(), candidate_limit=1, strategy=strategy) == RetrievalResult([expected], strategy)


def test_empty_branch_is_a_successful_search():
    movie, store = Movie(1, "A"), Mock(spec=SearchStore)
    store.search_sparse.return_value = []
    store.search_dense.return_value = [SearchHit(movie, 0.0)]
    pipeline = RetrievalPipeline(Mock(spec=TextEncoder), Mock(spec=TextEncoder), store)
    result = pipeline.search("a", filters=Filters(), candidate_limit=5, strategy="hybrid")
    assert result == RetrievalResult([Candidate(movie, e5_rank=1, e5_score=0.0, rrf_score=1 / 61)], "hybrid")


def test_empty_bm25_result_survives_e5_failure():
    dense, store = Mock(spec=TextEncoder), Mock(spec=SearchStore)
    store.search_sparse.return_value = []
    dense.encode_query.side_effect = RuntimeError("E5 unavailable")
    pipeline = RetrievalPipeline(Mock(spec=TextEncoder), dense, store)

    result = pipeline.search("a", filters=Filters(), candidate_limit=5, strategy="hybrid")

    assert result.strategy_used == "bm25"
    assert result.candidates == []
    assert [warning.code for warning in result.warnings] == ["RETRIEVAL_DEGRADED"]


@pytest.mark.parametrize("strategy", ["bm25", "transformer"])
def test_single_branch_failure_propagates_original_error(strategy):
    encoder = Mock(spec=TextEncoder)
    error = OSError("unavailable")
    encoder.encode_query.side_effect = error
    pipeline = RetrievalPipeline(encoder, encoder, Mock(spec=SearchStore))

    with pytest.raises(OSError) as raised:
        pipeline.search("a", filters=Filters(), candidate_limit=1, strategy=strategy)
    assert raised.value is error


def test_qdrant_transport_failure_degrades_hybrid_and_two_failures_raise():
    sparse, dense, client = Mock(spec=TextEncoder), Mock(spec=TextEncoder), Mock()
    sparse.encode_query.return_value = SparseVector([3], [2.0])
    dense.encode_query.return_value = [1.0]
    error = ResponseHandlingException(ConnectError("unreachable"))
    point = Mock(payload={"movie_id": 1, "title": "A"}, score=0.5)
    client.query_points.side_effect = [error, Mock(points=[point])]
    pipeline = RetrievalPipeline(sparse, dense, QdrantStore(client, "movies"))
    result = pipeline.search("a", filters=Filters(), candidate_limit=5, strategy="hybrid")
    assert result.strategy_used == "transformer"
    assert [warning.code for warning in result.warnings] == ["RETRIEVAL_DEGRADED"]
    assert result.candidates == [Candidate(Movie(1, "A"), e5_rank=1, e5_score=0.5)]
    client.query_points.side_effect = error
    with pytest.raises(RuntimeError, match="Both retrieval branches failed"):
        pipeline.search("a", filters=Filters(), candidate_limit=5, strategy="hybrid")
