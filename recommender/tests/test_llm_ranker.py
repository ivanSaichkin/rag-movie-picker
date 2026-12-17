import json
from unittest.mock import Mock

import httpx
import pytest

from movie_rag.adapters.openrouter import OpenRouterClient
from movie_rag.config import LLMSettings, SearchSettings
from movie_rag.diagnostics import Diagnostics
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
        ([(2, 0), (1, 1), (3, -1)], [1, 2], "generated", True),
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


def title_reply(titles, grade=1):
    picks = [{"title": title, "relevance": grade, "description": f"Описание {i}."} for i, title in enumerate(titles, 1)]
    return json.dumps({"picks": picks})


@pytest.mark.parametrize("titles_only", [False, True])
def test_fill_ten_with_three_matches_and_seven_alternatives(titles_only):
    pipeline, client = Mock(), Mock()
    movies = [Movie(i, f"Фильм {i}") for i in range(1, 13)]
    pipeline.search.return_value = RetrievalResult([Candidate(m) for m in movies], "hybrid")
    grades = [(8, 0), (5, 1), (9, 0), (3, 1), (7, 1), (2, 0), (6, 0), (1, 0), (4, 0), (10, 0)]
    if titles_only:
        client.complete.return_value = json.dumps(
            {"picks": [{"title": f"Фильм {i}", "relevance": grade, "description": f"Выбор {i}."} for i, grade in grades]}
        )
    else:
        client.complete.return_value = reply([(12, -1), *grades, (11, 0)])
    ranker = LLMRanker(client, context_bytes=24000, titles_only=titles_only)
    rec = Recommender(pipeline, SearchSettings(), movie_count=12, ranker=ranker)
    response = rec.recommend(RecommendRequest("кино", limit=10))
    client.complete.assert_called_once()
    assert [item.movie.movie_id for item in response.items] == [5, 3, 7, 8, 9, 2, 6, 1, 4, 10]
    assert response.has_matches and not response.warnings
    if titles_only:
        assert response.explanation.startswith("«Фильм 5»")
        assert response.explanation.count("Альтернатива") == 7


def test_titles_only_sends_strings_and_restores_catalog_cards():
    movies = [Movie(i, f"Фильм {i}", year=2000, overview="я" * 24000) for i in range(1, 201)]
    movies[1].title = movies[0].title
    pipeline, client = Mock(), Mock()
    pipeline.search.return_value = RetrievalResult([Candidate(movie) for movie in movies], "hybrid")
    client.complete.return_value = title_reply(["Фильм 200", "Фильм 1"])
    ranker = LLMRanker(client, context_bytes=24000, titles_only=True)
    rec = Recommender(pipeline, SearchSettings(), movie_count=200, ranker=ranker)
    trace = Diagnostics()
    response = rec.recommend(RecommendRequest("кино", limit=10, candidate_limit=200), diagnostics=trace)
    payload = json.loads(client.complete.call_args.args[1])
    assert payload == {"query": "кино", "limit": 10, "candidates": [movie.title for movie in movies]}
    assert trace.llm_candidate_ids == list(range(1, 201))
    assert response.has_matches and response.mode == "generated"
    assert [w.code for w in response.warnings] == ["FEWER_RESULTS"]
    assert [item.movie for item in response.items] == [movies[-1], movies[0]]
    assert response.explanation == "«Фильм 200» — Описание 1.\n\n«Фильм 1» — Описание 2."


@pytest.mark.parametrize("titles", [["Missing"], ["A", "A"], ["A", "B", "C"], [1]])
def test_titles_only_rejects_invalid_selection(titles):
    client = Mock()
    client.complete.return_value = title_reply(titles)
    ranker = LLMRanker(client, context_bytes=24000, titles_only=True)
    with pytest.raises(RankingUnavailable):
        ranker.rank("film", Filters(), [Candidate(Movie(i, title)) for i, title in enumerate("ABC", 1)], 2)


@pytest.mark.parametrize("titles, grades", [(["A"], [0]), ([], [])])
def test_titles_only_honors_context_and_alternatives(titles, grades):
    client = Mock()
    client.complete.return_value = title_reply(titles, grade=0)
    ranker = LLMRanker(client, context_bytes=3000, titles_only=True)
    result = ranker.rank("film", Filters(), [Candidate(Movie(10, "A")), Candidate(Movie(20, "я" * 2000))], 1)
    assert json.loads(client.complete.call_args.args[1])["candidates"] == ["A"]
    assert result.submitted_count == 1
    assert [item.relevance for item in result.assessments] == grades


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
