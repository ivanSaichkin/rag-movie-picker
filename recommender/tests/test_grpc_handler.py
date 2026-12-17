import hashlib
import json
import os
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock

import grpc
import httpx
import pytest
from qdrant_client import QdrantClient, models
from qdrant_client.http.exceptions import ResponseHandlingException

from movie_rag.adapters.grpc_handler import RagHandler, request_from_proto
from movie_rag.adapters.openrouter import OpenRouterClient
from movie_rag.adapters.qdrant_store import QdrantStore
from movie_rag.config import ServiceSettings, load_config
from movie_rag.indexing import read_manifest
from movie_rag.main import build_handler
from movie_rag.ranking.llm_ranker import LLMRanker
from rag.v1 import rag_pb2 as pb
from rag.v1 import rag_pb2_grpc as rpc


@pytest.fixture
def index(tmp_path):
    catalog = {"movie_count": 1, "genres": [{"id": 878, "name": "Science Fiction"}], "year_from": 2010, "year_to": 2010}
    manifest = {
        "version": 2,
        "config": {
            "format": "movie-text-v2",
            "collection": "movies",
            "vectors": ["bm25"],
            "bm25": {"tokenizer": "snowball-ru-en-v1", "k1": 1.5, "b": 0.75},
        },
        "vector_schema": {"enabled_vectors": ["bm25"], "dimension": None},
        "catalog": catalog,
        "bm25": {"tokenizer": "snowball-ru-en-v1", "vocabulary": ["film"], "df": [1], "n": 1, "avgdl": 1, "k1": 1.5, "b": 0.75},
    }
    index_id = hashlib.sha256(json.dumps(manifest, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    manifest.update(status="ready", index_id=index_id)
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    settings = ServiceSettings.model_validate(
        {
            "index": {"enabled_vectors": ["bm25"], "state_dir": str(tmp_path)},
            "qdrant": {"collection": "movies"},
            "search": {"default_strategy": "bm25", "default_results": 2},
        }
    )
    with closing(QdrantClient(":memory:")) as client:
        client.create_collection("movies", vectors_config={}, sparse_vectors_config={"bm25": models.SparseVectorParams()})
        client.upsert(
            "movies",
            points=[
                models.PointStruct(
                    id=1,
                    vector={"bm25": models.SparseVector(indices=[0], values=[1.0])},
                    payload={
                        "movie_id": 1,
                        "title": "Film",
                        "genres": catalog["genres"],
                        "genre_ids": [878],
                        "year": 2010,
                        "overview": "A journey to space.",
                        "vote_count": 14,
                        "index_id": index_id,
                    },
                )
            ],
        )
        yield settings, path, client


@pytest.fixture
def channel_for_handler():
    with ThreadPoolExecutor(max_workers=2) as workers:
        server = grpc.server(workers)
        port = server.add_insecure_port("127.0.0.1:0")
        with grpc.insecure_channel(f"127.0.0.1:{port}") as channel:

            def start(handler):
                rpc.add_RagServiceServicer_to_server(handler, server)
                server.start()
                return rpc.RagServiceStub(channel)

            try:
                yield start
            finally:
                server.stop(0).wait()


@pytest.mark.integration
def test_catalog_and_recommend_over_grpc(index, channel_for_handler, tmp_path, monkeypatch):
    journal = tmp_path / "impressions.jsonl"
    monkeypatch.setenv("MOVIE_RAG_IMPRESSIONS_PATH", str(journal))
    key = "11073c44-dbfa-4bbd-8d42-64a1354ef9a9"
    stub = channel_for_handler(build_handler(*index))
    catalog = stub.GetCatalog(pb.GetCatalogRequest(), timeout=5)
    assert catalog.movie_count == 1 and catalog.genres[0].id == 878 and catalog.year_from == 2010
    assert catalog.default_results == 2 and list(catalog.available_strategies) == ["bm25"]
    request = pb.RecommendRequest(query="films", filters=pb.Filters(genre_ids=[878]), recommendation_id=key)
    response = stub.Recommend(request, timeout=5)
    assert response.mode == "retrieval_only" and response.strategy_used == "bm25"
    assert response.items[0].movie.title == "Film" and response.items[0].movie.genres == catalog.genres
    assert not response.HasField("has_matches") and not response.items[0].HasField("reason")
    assert response.warnings[0].code == "FEWER_RESULTS"
    inspected = stub.InspectRecommendation(pb.RecommendRequest(query="films", disable_llm=True), timeout=5)
    assert inspected.response == response
    assert inspected.diagnostics.candidates[0].movie.title == "Film"
    assert not inspected.diagnostics.llm_calls
    empty = stub.Recommend(pb.RecommendRequest(query="unmatched"), timeout=5)
    row = json.loads(journal.read_text())
    assert row["recommendation_id"] == key and row["movie_id"] == response.items[0].movie.movie_id
    assert row["filters"]["genre_ids"] == [878]
    assert empty.mode == "empty" and empty.HasField("has_matches") and not empty.has_matches
    assert empty.HasField("explanation") and empty.warnings[0].code == "NO_MATCHES"
    for request in (pb.RecommendRequest(query="x", limit=0), pb.RecommendRequest(query="x", strategy="hybrid")):
        with pytest.raises(grpc.RpcError) as error:
            stub.Recommend(request, timeout=5)
        assert error.value.code() == grpc.StatusCode.INVALID_ARGUMENT


@pytest.mark.parametrize(
    "error, status", [(ConnectionError(), grpc.StatusCode.UNAVAILABLE), (ValueError(), grpc.StatusCode.INTERNAL)]
)
def test_server_errors_are_not_invalid_requests(channel_for_handler, error, status):
    recommender = Mock()
    recommender.recommend.side_effect = error
    stub = channel_for_handler(RagHandler(recommender, pb.Catalog(), Mock()))
    with pytest.raises(grpc.RpcError) as rpc_error:
        stub.Recommend(pb.RecommendRequest(query="film"), timeout=5)
    assert rpc_error.value.code() == status


def test_optional_request_fields():
    request = pb.RecommendRequest(query="film", generate_explanations=False, filters=pb.Filters(min_rating=0))
    converted = request_from_proto(request)
    assert converted.generate_explanations is False and converted.filters.min_rating == 0
    assert converted.limit is None and converted.candidate_limit is None and converted.strategy is None


@pytest.mark.integration
def test_get_movie_over_grpc(index, channel_for_handler):
    stub = channel_for_handler(build_handler(*index))
    movie = stub.GetMovie(pb.GetMovieRequest(movie_id=1), timeout=5)
    assert movie == pb.Movie(
        movie_id=1,
        title="Film",
        year=2010,
        genres=[pb.Genre(id=878, name="Science Fiction")],
        overview="A journey to space.",
        vote_count=14,
    )
    assert not movie.HasField("rating")
    for movie_id, status in (
        (0, grpc.StatusCode.INVALID_ARGUMENT),
        (-1, grpc.StatusCode.INVALID_ARGUMENT),
        (2, grpc.StatusCode.NOT_FOUND),
    ):
        with pytest.raises(grpc.RpcError) as error:
            stub.GetMovie(pb.GetMovieRequest(movie_id=movie_id), timeout=5)
        assert error.value.code() == status


def test_get_movie_reports_unavailable_storage(channel_for_handler):
    client = Mock(spec=QdrantClient)
    client.retrieve.side_effect = ResponseHandlingException(httpx.ConnectError("unreachable"))
    stub = channel_for_handler(RagHandler(Mock(), pb.Catalog(), QdrantStore(client, "movies")))
    with pytest.raises(grpc.RpcError) as error:
        stub.GetMovie(pb.GetMovieRequest(movie_id=1), timeout=5)
    assert error.value.code() == grpc.StatusCode.UNAVAILABLE
    client.retrieve.assert_called_once_with("movies", ids=[1], with_payload=True, with_vectors=False)


@pytest.mark.integration
def test_llm_over_grpc_uses_catalog_card_and_explicit_request_override(index, channel_for_handler):
    settings, manifest_path, qdrant = index
    settings.llm.enabled = True
    settings.llm.model = "test-model"
    settings.search = settings.search.model_copy(update={"generate_explanations": False})

    calls = []

    def respond(request):
        calls.append(request)
        messages = json.loads(request.content)["messages"]
        (card,) = json.loads(messages[1]["content"])["candidates"]
        assert card["title"] == "Film" and card["genres"] == ["Science Fiction"]
        content = json.dumps({"assessments": [{"movie_id": card["movie_id"], "relevance": 1}], "explanation": "Начните с Film."})
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

    with httpx.Client(transport=httpx.MockTransport(respond)) as http:
        ranker = LLMRanker(OpenRouterClient(http, settings.llm, "test"), context_bytes=settings.llm.context_bytes)
        stub = channel_for_handler(build_handler(settings, manifest_path, qdrant, ranker=ranker))
        guest = pb.RecommendRequest(query="films", limit=1, generate_explanations=True, disable_llm=True)
        before = stub.Recommend(guest, timeout=5)
        response = stub.Recommend(pb.RecommendRequest(query="films", limit=1, generate_explanations=True), timeout=5)
        after = stub.Recommend(guest, timeout=5)
    assert len(calls) == 1
    assert before == after and after.mode == "retrieval_only"
    assert after.items == response.items and not after.HasField("explanation")
    assert response.mode == "generated" and response.strategy_used == "bm25" and response.has_matches
    assert response.explanation == "Начните с Film."
    assert response.items[0].movie.title == "Film" and not response.items[0].HasField("reason")


@pytest.mark.integration
def test_compact_explanation_and_separate_journals(index, channel_for_handler, tmp_path, monkeypatch):
    settings, manifest, qdrant = index
    settings.llm.enabled = True
    settings.llm.model = "local-test"
    shows = tmp_path / "impressions.jsonl"
    rankings = tmp_path / "ranking.jsonl"
    monkeypatch.setenv("MOVIE_RAG_IMPRESSIONS_PATH", str(shows))
    monkeypatch.setenv("MOVIE_RAG_RANKING_PATH", str(rankings))
    explanation = "В центре этих историй — выбор между полётом и возвращением домой."

    def respond(request):
        packet = json.loads(request.content)
        assert json.loads(packet["messages"][1]["content"])["candidates"] == [[0, "Film", 2010]]
        schema = packet["response_format"]["json_schema"]["schema"]
        assert set(schema["required"]) == {"picks", "explanation"}
        assert set(schema["$defs"]["TitlePick"]["properties"]) == {"index", "relevance"}
        content = json.dumps({"picks": [{"index": 0, "relevance": 1}], "explanation": explanation})
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}], "extra": "secret-key"})

    with httpx.Client(transport=httpx.MockTransport(respond)) as http:
        ranker = LLMRanker(OpenRouterClient(http, settings.llm, "secret-key"), context_bytes=24000, titles_only=True)
        stub = channel_for_handler(build_handler(settings, manifest, qdrant, ranker=ranker))
        request = pb.RecommendRequest(query="films", limit=1, generate_explanations=True)
        response = stub.Recommend(request, timeout=5)
        assert response.explanation == explanation and not response.items[0].HasField("reason")
        stub.InspectRecommendation(request, timeout=5)
        stub.Recommend(pb.RecommendRequest(query="unmatched"), timeout=5)

    show = json.loads(shows.read_text())
    raw = rankings.read_text(encoding="utf-8")
    full, empty = [json.loads(line) for line in raw.splitlines()]
    assert full["recommendation_id"] == show["recommendation_id"]
    assert full["llm_candidate_ids"] == full["result_movie_ids"] == [show["movie_id"]]
    assert full["candidates"][0]["year"] == 2010
    assert full["llm_calls"][0]["attempts"][0]["http_status"] == 200
    assert "secret-key" not in raw and "Authorization" not in raw
    assert "llm_calls" not in show and "query" not in show
    assert empty["mode"] == "empty" and empty["result_movie_ids"] == []


@pytest.mark.model
@pytest.mark.skipif(os.getenv("RUN_BASELINE_75K") != "1", reason="Requires the private 75k snapshot, Qdrant and cached E5")
def test_replay_baseline_75k(channel_for_handler):
    root = Path(__file__).resolve().parents[1]
    settings = load_config(root / "config.baseline.toml")
    assert not settings.llm.enabled and settings.transformer.local_only
    manifest = settings.index.state_dir / "manifest.json"
    assert read_manifest(manifest)["index_id"] == "3146c16fd38e1faa91d5b8ea2af8a72f4490ce6f1872137e3493f562aef6b511"

    snapshot = (root.parent / "evaluation/results/baseline-75k-top5.json").read_bytes()
    assert hashlib.sha256(snapshot).hexdigest() == "f342c1899c5e45f9136b966bb64f0d54e8e091958908dc58d42491c637c6adbb"
    cases = json.loads(snapshot)["requests"]
    assert len(cases) == 10
    with closing(QdrantClient(url=settings.qdrant.url, timeout=10)) as client:
        stub = channel_for_handler(build_handler(settings, manifest, client))
        catalog = stub.GetCatalog(pb.GetCatalogRequest(), timeout=5)
        assert catalog.movie_count == 75000 and catalog.default_strategy == "hybrid"
        for case in cases:
            request = pb.RecommendRequest(
                query=case["query"],
                filters=pb.Filters(**case["filters"]),
                strategy=case["requested_strategy"],
                limit=case["requested_k"],
                generate_explanations=False,
                disable_llm=True,
            )
            expected = [item["movie_id"] for item in case["items"]]
            for attempt in (1, 2):
                result = stub.Recommend(request, timeout=60)
                label = (case["query_id"], attempt)
                assert result.mode == case["mode"] == "retrieval_only", label
                assert result.strategy_used == case["strategy_used"] == "hybrid", label
                assert len(result.items) == request.limit == 5, label
                assert [item.movie.movie_id for item in result.items] == expected, label
                assert not result.warnings, label
