import json
from unittest.mock import Mock

import httpx
import pytest

from movie_rag.adapters.grpc_handler import RagHandler
from movie_rag.adapters.openrouter import OpenRouterClient
from movie_rag.config import LLMSettings, SearchSettings
from movie_rag.models import Candidate, Movie
from movie_rag.ranking.llm_ranker import LLMRanker
from movie_rag.recommender import Recommender
from movie_rag.retrieval import RetrievalResult
from rag.v1 import rag_pb2 as pb


@pytest.fixture
def context():
    ctx = Mock()
    ctx.invocation_metadata.return_value = []
    ctx.time_remaining.return_value = 5
    return ctx


def handler(http, context_bytes=24000):
    pipeline = Mock()
    pipeline.search.return_value = RetrievalResult(
        [
            Candidate(Movie(1, "Первый"), rrf_score=0.02),
            Candidate(Movie(2, "Второй", overview="x" * 5000), rrf_score=0.01),
        ],
        "hybrid",
    )
    client = OpenRouterClient(http, LLMSettings(model="test-model"), "test-secret")
    service = Recommender(pipeline, SearchSettings(), movie_count=3, ranker=LLMRanker(client, context_bytes=context_bytes))
    return RagHandler(service, pb.Catalog(available_strategies=["hybrid"]), Mock())


def test_inspection_shows_trimmed_context_without_secrets(context, monkeypatch):
    # A mock HTTP round trip can complete within a single system clock tick.
    now = 0.0
    for module in ("adapters.grpc_handler", "ranking.llm_ranker", "adapters.openrouter"):
        monkeypatch.setattr(f"movie_rag.{module}.monotonic", lambda: now)

    def respond(request):
        nonlocal now
        now += 0.125
        content = json.dumps({"assessments": [{"movie_id": 1, "relevance": 1}], "explanation": "Первый."})
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}], "meta": "test-secret"})

    request = pb.RecommendRequest(query="кино", limit=1, candidate_limit=3)
    with httpx.Client(transport=httpx.MockTransport(respond)) as http:
        service = handler(http, context_bytes=3000)
        inspection = service.InspectRecommendation(request, context)
        assert service.Recommend(request, context) == inspection.response
    assert inspection.response.mode == "generated"
    trace = inspection.diagnostics
    assert trace.requested_candidate_limit == 3
    assert [c.movie.movie_id for c in trace.candidates] == [1, 2]
    assert trace.candidates[0].score == 0.02
    assert list(trace.llm_candidate_ids) == [1]
    (call,) = trace.llm_calls
    assert json.loads(call.request_json)["model"] == "test-model"
    assert call.attempts[0].http_status == 200
    assert "test-secret" not in str(trace)
    assert trace.timings_ms["rag_total"] >= call.elapsed_ms == 125


@pytest.mark.parametrize("status", [200, 503])
def test_inspection_records_failed_ranking_and_search_fallback(context, status):
    def respond(request):
        return httpx.Response(status, json={"choices": [{"message": {"content": "not-json"}}]})

    with httpx.Client(transport=httpx.MockTransport(respond)) as http:
        inspection = handler(http).InspectRecommendation(pb.RecommendRequest(query="кино", limit=1), context)
    assert inspection.response.mode == "retrieval_only"
    (call,) = inspection.diagnostics.llm_calls
    assert call.attempts[0].http_status == status
    assert call.validation_error


def test_invalid_request_has_no_successful_response(context):
    with httpx.Client() as http:
        result = handler(http).InspectRecommendation(pb.RecommendRequest(query="кино", limit=5, candidate_limit=3), context)
    assert result.error_code == "INVALID_ARGUMENT" and not result.HasField("response")
