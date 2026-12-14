import json
from unittest.mock import Mock

import httpx
import pytest

from movie_rag.adapters.openrouter import OpenRouterClient
from movie_rag.config import LLMSettings, SearchSettings
from movie_rag.models import Candidate, Filters, Movie, RecommendRequest
from movie_rag.ranking.llm_ranker import LLMRanker, RankingUnavailable
from movie_rag.recommender import Recommender
from movie_rag.retrieval import RetrievalResult


def reply(grades):
    return json.dumps(
        {
            "assessments": [{"movie_id": movie_id, "relevance": grade} for movie_id, grade in grades],
            "explanation": "Начните с камерной истории.",
        }
    )


@pytest.mark.parametrize(
    ("grades", "expected_ids", "mode", "matches"),
    [
        ([(3, 1), (2, 0), (1, 1)], [3, 1], "generated", True),
        ([(2, 0), (1, 1), (3, -1)], [1], "generated", True),
        ([(3, -1), (2, 0), (1, 0)], [2, 1], "generated", False),
        ([(1, -1), (2, -1), (3, -1)], [], "empty", False),
    ],
)
def test_ranked_response(grades, expected_ids, mode, matches):
    movies = [Movie(i, str(i)) for i in (1, 2, 3)]
    pipeline, client = Mock(), Mock()
    pipeline.search.return_value = RetrievalResult([Candidate(m) for m in movies], "bm25")
    client.complete.return_value = reply(grades)
    rec = Recommender(pipeline, SearchSettings(), movie_count=80, ranker=LLMRanker(client, context_bytes=24000))
    filters = Filters(year_from=1990)
    result = rec.recommend(RecommendRequest("ограбление", limit=2, filters=filters))
    pipeline.search.assert_called_once_with("ограбление", filters=filters, candidate_limit=30, strategy="hybrid")
    assert [item.movie.movie_id for item in result.items] == expected_ids
    assert all(item.movie is movies[item.movie.movie_id - 1] for item in result.items)
    assert (result.mode, result.has_matches, result.strategy_used) == (mode, matches, "bm25")
    assert result.explanation == "Начните с камерной истории."
    payload = json.loads(client.complete.call_args.args[1])
    assert payload["query"] == "ограбление" and payload["filters"]["year_from"] == 1990 and payload["limit"] == 2
    assert [m["movie_id"] for m in payload["candidates"]] == [1, 2, 3]


@pytest.mark.parametrize(
    "content",
    [
        "not-json",
        reply([(10, 1)]),
        reply([]),
        reply([(1, 1), (1, 0)]),
        reply([(1, 2)]),
        reply([(1, True)]),
        reply([(1, "1")]),
        '{"assessments":[{"movie_id":1,"relevance":0}],"explanation":"  "}',
    ],
)
def test_invalid_response_returns_search_top(content):
    pipeline, client = Mock(), Mock()
    pipeline.search.return_value = RetrievalResult([Candidate(Movie(1, "A"))], "hybrid")
    client.complete.return_value = content
    rec = Recommender(pipeline, SearchSettings(), movie_count=1, ranker=LLMRanker(client, context_bytes=24000))
    result = rec.recommend(RecommendRequest("a", limit=1))
    assert result.mode == "retrieval_only" and result.has_matches is None and result.explanation is None
    assert result.items[0].movie.movie_id == 1
    assert [w.code for w in result.warnings] == ["GENERATION_UNAVAILABLE"]


def test_only_complete_cards_are_sent_and_unknown_evaluations_are_rejected():
    candidates = [Candidate(Movie(1, "First")), Candidate(Movie(2, "Second", overview="я" * 24000))]
    client = Mock()
    ranker = LLMRanker(client, context_bytes=24000)
    client.complete.return_value = reply([(1, 1)])
    ranker.rank("film", Filters(), candidates, 2)
    assert [c["movie_id"] for c in json.loads(client.complete.call_args.args[1])["candidates"]] == [1]
    client.complete.return_value = reply([(2, 1)])
    with pytest.raises(RankingUnavailable):
        ranker.rank("film", Filters(), candidates, 2)


@pytest.mark.parametrize(
    ("no_candidates", "disable_llm", "generate", "default"),
    [
        (True, False, True, True),
        (False, True, True, True),
        (False, False, False, True),
        (False, False, None, False),
    ],
)
def test_skips_provider(no_candidates, disable_llm, generate, default):
    pipeline, ranker = Mock(), Mock()
    pipeline.search.return_value = RetrievalResult([] if no_candidates else [Candidate(Movie(1, "A"))], "hybrid")
    rec = Recommender(pipeline, SearchSettings(generate_explanations=default), movie_count=1, ranker=ranker)
    result = rec.recommend(RecommendRequest("a", disable_llm=disable_llm, generate_explanations=generate))
    ranker.rank.assert_not_called()
    assert result.mode == ("empty" if no_candidates else "retrieval_only")
    assert "GENERATION_UNAVAILABLE" not in [w.code for w in result.warnings]


def test_openrouter_configuration_and_provider_failure():
    def respond(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        assert request.url.path == "/api/v1/chat/completions"
        assert payload["response_format"]["json_schema"]["strict"] is True
        assert payload["reasoning"] == {"enabled": False}
        assert request.extensions["timeout"]["read"] == 2
        return httpx.Response(503)

    with httpx.Client(transport=httpx.MockTransport(respond)) as http:
        client = OpenRouterClient(http, LLMSettings(model="test", reasoning_enabled=False), "test-key")
        with pytest.raises(RankingUnavailable):
            client.complete("system", "user", {}, timeout=2)
