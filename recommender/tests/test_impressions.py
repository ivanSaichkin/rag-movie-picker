import json
from unittest.mock import Mock
from uuid import UUID, uuid4

from movie_rag.adapters.grpc_handler import RagHandler
from movie_rag.adapters.impressions import ImpressionJournal
from movie_rag.config import SearchSettings
from movie_rag.diagnostics import Diagnostics
from movie_rag.models import Candidate, Movie, RecommendRequest
from movie_rag.ranking.llm_ranker import MovieAssessment, RankingResult
from movie_rag.ranking.weighted import Feature
from movie_rag.recommender import Recommender
from movie_rag.retrieval import RetrievalResult
from rag.v1 import rag_pb2 as pb


class SyntheticPipeline:
    def search(self, query, **kwargs):
        candidates = [Candidate(Movie(i, "private"), bm25_rank=i, bm25_score=4 - i) for i in (1, 2, 3)]
        return RetrievalResult(candidates if query != "empty" else [], "bm25")


class SyntheticRanker:
    def rank(self, *args, **kwargs):
        return RankingResult(
            assessments=[MovieAssessment(movie_id=i, relevance=grade) for i, grade in [(3, 1), (1, 1), (2, -1)]],
            explanation="private",
        )


def synthetic_recommender(rerank=True):
    return Recommender(
        SyntheticPipeline(),
        SearchSettings(rerank=rerank),
        movie_count=3,
        ranker=SyntheticRanker(),
        features={"extra": lambda query, pool: Feature(0.5, {3: 0.4})},
    )


def read_rows(path):
    return [json.loads(line) for line in path.read_text().splitlines()]


def test_rotation_keeps_complete_answers_and_bounds_backups(tmp_path):
    path = tmp_path / "rows"
    journal = ImpressionJournal(path, max_bytes=1, backups=1)
    trace = Diagnostics()
    request = RecommendRequest("private")
    response = synthetic_recommender().recommend(request, diagnostics=trace)
    ids = [str(uuid4()) for _ in range(3)]
    for key in ids:
        journal.record(
            key,
            request,
            trace,
            request_id="trace-1",
            mode=response.mode,
            strategy=response.strategy_used,
            movie_ids=[item.movie.movie_id for item in response.items],
        )
    assert not (tmp_path / "rows.2").exists()
    for file, key in [(path, ids[2]), (tmp_path / "rows.1", ids[1])]:
        assert [(row["recommendation_id"], row["movie_id"]) for row in read_rows(file)] == [(key, 3), (key, 1)]


def run_handler(monkeypatch, path, *, rerank=True):
    monkeypatch.setenv("MOVIE_RAG_IMPRESSIONS_PATH", str(path))
    handler = RagHandler(synthetic_recommender(rerank), pb.Catalog(), Mock())
    context = Mock()
    context.invocation_metadata.return_value = [("x-request-id", "same-trace")]
    context.time_remaining.return_value = None
    return handler, context


def test_only_final_items_with_unweighted_features(tmp_path, monkeypatch):
    path = tmp_path / "rows"
    handler, context = run_handler(monkeypatch, path)
    request = pb.RecommendRequest(query="private", limit=2)
    handler.InspectRecommendation(request, context)
    handler.Recommend(pb.RecommendRequest(query="empty"), context)
    assert not path.exists()
    response = handler.Recommend(request, context)
    rows = read_rows(path)
    assert [row["movie_id"] for row in rows] == [item.movie.movie_id for item in response.items] == [3, 1]
    assert [row["position"] for row in rows] == [1, 2]
    assert [row["input_rank"] for row in rows] == [3, 1]
    assert {row["request_id"] for row in rows} == {"same-trace"}
    assert len({UUID(row["recommendation_id"]) for row in rows}) == 1
    assert len({row["timestamp"] for row in rows}) == 1
    assert rows[0]["algorithm_version"] == "weighted-v1" and rows[0]["feature_version"] == "v1"
    assert rows[0]["features"]["extra"] == 0.4 and rows[0]["final_score"] == 0.2
    assert rows[0]["bm25_score"] == 1 and rows[0]["bm25_rank"] == 3
    assert "private" not in path.read_text() and "relevance" not in path.read_text()


def test_requests_with_same_trace_and_rerank_off(tmp_path, monkeypatch):
    path = tmp_path / "rows"
    handler, context = run_handler(monkeypatch, path, rerank=False)
    for _ in range(2):
        handler.Recommend(pb.RecommendRequest(query="private", limit=1, disable_llm=True), context)
    rows = read_rows(path)
    assert len(rows) == len({UUID(row["recommendation_id"]) for row in rows}) == 2
    assert {row["request_id"] for row in rows} == {"same-trace"}
    assert rows[0]["algorithm_version"] == "retrieval-v1"
    assert rows[0]["final_score"] == rows[0]["bm25_score"] == 3


def test_write_failure_preserves_response(tmp_path, monkeypatch, caplog):
    handler, context = run_handler(monkeypatch, tmp_path)
    response = handler.Recommend(pb.RecommendRequest(query="private"), context)
    assert [item.movie.movie_id for item in response.items] == [3, 1]
    assert "Impression write failed" in caplog.text


def test_ranking_includes_unselected_candidates_and_failure_is_isolated(tmp_path, monkeypatch, caplog):
    ranking = tmp_path / "ranking.jsonl"
    monkeypatch.setenv("MOVIE_RAG_RANKING_PATH", str(ranking))
    handler, context = run_handler(monkeypatch, tmp_path)
    request = pb.RecommendRequest(query="private", limit=1, disable_llm=True)
    handler.Recommend(request, context)
    (row,) = read_rows(ranking)
    assert len(row["candidates"]) == 3 and row["result_movie_ids"] == [1]
    assert row["llm_calls"] == [] and row["candidates"][0]["features"]["retrieval"] == 1

    monkeypatch.setenv("MOVIE_RAG_RANKING_PATH", str(tmp_path))
    shows = tmp_path / "shows.jsonl"
    handler, context = run_handler(monkeypatch, shows)
    response = handler.Recommend(request, context)
    assert read_rows(shows)[0]["movie_id"] == response.items[0].movie.movie_id
    assert "Ranking write failed" in caplog.text
