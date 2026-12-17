import csv
import json
from contextlib import closing
from unittest.mock import Mock

import pytest
from qdrant_client import QdrantClient

from movie_rag.adapters.qdrant_store import QdrantStore
from movie_rag.config import SearchSettings, load_config
from movie_rag.diagnostics import Diagnostics
from movie_rag.indexing import import_index
from movie_rag.main import build_handler
from movie_rag.models import Candidate, Genre, Movie, RecommendRequest
from movie_rag.ranking.weighted import Feature
from movie_rag.recommender import Recommender
from movie_rag.retrieval import RetrievalResult
from rag.v1 import rag_pb2 as pb


def run(pool, query="комедия без крови", features=None, **options):
    pipeline = Mock()
    pipeline.search.return_value = RetrievalResult(pool, "hybrid")
    settings = SearchSettings(genre_preferences=True, exclusions=True, **options)
    service = Recommender(pipeline, settings, movie_count=100, features=features)
    trace = Diagnostics()
    result = service.recommend(RecommendRequest(query, limit=5), diagnostics=trace)
    return [item.movie.movie_id for item in result.items], trace, [w.code for w in result.warnings]


def test_weights_and_exclusion_are_applied_once():
    comedy = [Genre(35, "Comedy")]
    pool = [
        Candidate(Movie(1, "A", overview="сцены крови"), rrf_score=1),
        Candidate(Movie(2, "B", overview="без крови"), rrf_score=0.3),
        Candidate(Movie(3, "C", genres=comedy), rrf_score=0.2),
        Candidate(Movie(4, "D", genres=comedy, overview="без крови"), rrf_score=0.1),
    ]
    ids, trace, warnings = run(pool, rerank=True, genre_weight=0.6)
    assert ids == [2, 3, 4]
    assert warnings == ["EXCLUSION_UNCERTAIN", "FEWER_RESULTS"]
    assert trace.ranking.weights == {"retrieval": 1, "genre": 0.6, "exclusion": -0.2}
    row = trace.ranking.pool[1]
    assert row.input_rank == 2
    assert row.features == pytest.approx({"retrieval": 0.5, "genre": 1, "exclusion": 1})
    assert row.final_score == pytest.approx(0.9)
    assert run(pool, rerank=True, genre_weight=0.8)[0] == [3, 2, 4]
    assert run(pool, rerank=True, retrieval_weight=0)[0] == [4, 3, 2]
    assert run(pool, rerank=False)[0] == [4, 3, 2]
    assert run(pool[:1], rerank=True)[2] == ["NO_MATCHES"]


def test_stable_ties_missing_data_and_request_features():
    pool = [Candidate(Movie(i, str(i))) for i in (8, 4, 5)]
    features = {
        "first": Mock(return_value=Feature(0.5, {4: 1})),
        "second": Mock(return_value=Feature(-1, {5: 1, 8: float("nan")})),
    }
    ids, trace, _ = run(pool, "лес", features, rerank=True)
    assert ids == [4, 8, 5]
    assert trace.ranking.weights == {"retrieval": 1, "genre": 0, "exclusion": 0, "first": 0.5, "second": -1}
    for provider in features.values():
        provider.assert_called_once_with("лес", pool)
    for candidate in pool:
        candidate.rrf_score = 0.03
    assert run(pool, "лес", rerank=True)[0] == [8, 4, 5]
    assert run(pool, "лес", features, rerank=False)[0] == [8, 4, 5]
    with pytest.raises(ValueError, match="reserved"):
        run(pool, "лес", {"genre": Mock()}, rerank=True)


@pytest.mark.parametrize("weight", [-1, float("inf"), float("nan"), True])
def test_invalid_weight(weight):
    with pytest.raises(ValueError):
        SearchSettings(genre_weight=weight)


@pytest.mark.integration
def test_config_to_inspection_and_final_five(tmp_path, monkeypatch):
    config = tmp_path / "config.toml"
    config.write_text(
        """
[index]
enabled_vectors = ["bm25","transformer"]
state_dir = "index"
dataset_path = "movies.csv"
[search]
query_preparer = true
genre_preferences = true
movie_titles = true
exclusions = true
rerank = true
genre_weight = 2.0
rrf_e5_weight = 1.5
generate_explanations = false
""",
        encoding="utf8",
    )
    settings = load_config(config)
    with settings.index.dataset_path.open("w", encoding="utf8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["id", "title", "overview", "genres", "release_date"])
        for i in range(1, 10):
            genre = 27 if i == 2 else 35 if i in (7, 8, 9) else 18
            writer.writerow(
                [
                    i,
                    "Орбита" if i == 1 else f"Картина {i}",
                    "космос комедия",
                    json.dumps([{"id": genre, "name": "genre"}]),
                    "1980-01-01" if i == 3 else "2001-01-01",
                ]
            )
    vector = [1.0] + [0.0] * 383
    dense = Mock()
    dense.encode_documents.side_effect = lambda texts: [vector for _ in texts]
    dense.encode_query.return_value = vector
    monkeypatch.setattr("movie_rag.main.E5Encoder.__init__", lambda self, **kwargs: None)
    monkeypatch.setattr("movie_rag.main.E5Encoder.encode_query", dense.encode_query)
    ctx = Mock()
    impressions = tmp_path / "impressions.jsonl"
    ranking = tmp_path / "ranking.jsonl"
    monkeypatch.setenv("MOVIE_RAG_IMPRESSIONS_PATH", str(impressions))
    monkeypatch.setenv("MOVIE_RAG_RANKING_PATH", str(ranking))
    ctx.invocation_metadata.return_value = [("x-request-id", "guest.42")]
    ctx.time_remaining.return_value = None
    with closing(QdrantClient(":memory:")) as client:
        import_index(settings, QdrantStore(client, settings.qdrant.collection), dense)
        handler = build_handler(settings, settings.index.state_dir / "manifest.json", client)
        request = pb.RecommendRequest(
            query="Посоветуйте комедию без ужасов", filters=pb.Filters(year_from=2000), limit=5, candidate_limit=9
        )
        inspection = handler.InspectRecommendation(request, ctx)
        dense.encode_query.assert_called_once_with("комедию")
        assert handler.Recommend(request, ctx) == inspection.response
        trace = pb.RequestDiagnostics.FromString(inspection.diagnostics.SerializeToString())
        row = json.loads(ranking.read_text(encoding="utf-8"))
        shows = [json.loads(line) for line in impressions.read_text().splitlines()]
        assert row["request_id"] == "guest.42" and all(show["request_id"] == row["request_id"] for show in shows)
        assert row["algorithm_version"] == "weighted-v1"
        assert shows[0]["e5_weight"] == 1.5
        assert row["weights"]["genre"] == 2
        assert shows[0]["genre_groups"] == [[35]]
        pool = row["candidates"]
        assert len(pool) == 7
        assert all(c["bm25_rank"] and c["e5_rank"] and c["rrf_score"] for c in pool)
        assert [c["rrf_score"] for c in pool] == [c.score for c in trace.candidates]
        ids = [i.movie.movie_id for i in inspection.response.items]
        assert ids == [c["movie_id"] for c in pool[:5]] == [show["movie_id"] for show in shows]
        assert set(ids[:3]) == {7, 8, 9}
        assert not {2, 3}.intersection(ids)
        request.query = "Посоветуйте «Орбита» без ужасов"
        dense.encode_query.reset_mock()
        second = handler.InspectRecommendation(request, ctx)
        dense.encode_query.assert_not_called()
        eligible = {1, 4, 5, 6, 7, 8, 9}
        assert {i.movie.movie_id for i in second.diagnostics.candidates} == eligible
        request.limit = 7
        response = handler.Recommend(request, ctx)
        assert {i.movie.movie_id for i in response.items} == eligible
        assert "FEWER_RESULTS" not in [w.code for w in response.warnings]

        request.query = "Посоветуйте кино без ужасов, кроме «Орбита»"
        response = handler.Recommend(request, ctx)
        assert {i.movie.movie_id for i in response.items} == eligible - {1}
        assert "FEWER_RESULTS" in [w.code for w in response.warnings]


@pytest.mark.parametrize("weight,expected", [(0.35, [1, 4]), (0, [1, 2])])
def test_alternative_search_obeys_exclusions_before_truncation(weight, expected):
    pipeline = Mock()
    pool = [Candidate(Movie(i, "A", genres=[Genre(35, "Comedy")]), bm25_rank=i) for i in (1, 2)]
    extra = [
        Candidate(Movie(i, "B", genres=[Genre(18, "Drama")], overview=overview), bm25_rank=i - 2)
        for i, overview in [(3, "сцены крови"), (4, "без крови")]
    ]
    pipeline.search.side_effect = [RetrievalResult(pool, "bm25"), RetrievalResult(extra, "bm25")]
    settings = SearchSettings(genre_preferences=True, exclusions=True, rerank=True, genre_weight=weight)
    trace = Diagnostics()
    service = Recommender(pipeline, settings, movie_count=4)
    response = service.recommend(RecommendRequest("комедия или драма без крови", limit=2, candidate_limit=2), diagnostics=trace)
    assert [item.movie.movie_id for item in response.items] == expected
    assert len(trace.candidates) == 2
    assert len(trace.ranking.pool) == (3 if weight else 2)
    if weight:
        added = next(row for row in trace.ranking.pool if row.movie_id == 4)
        assert added.supplemental_genre == 18 and added.bm25_rank == 2
        assert added.rrf_score is None
    else:
        pipeline.search.assert_called_once()
