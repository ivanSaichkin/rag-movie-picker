import hashlib
import json
from pathlib import Path
from unittest.mock import Mock

import numpy as np
import pytest

from movie_rag.config import IndexSettings, SearchSettings, ServiceSettings
from movie_rag.diagnostics import Diagnostics
from movie_rag.encoders.e5 import E5Encoder
from movie_rag.indexing import fingerprint
from movie_rag.main import build_handler
from movie_rag.models import Candidate, Filters, Movie, RecommendRequest, SearchStrategy
from movie_rag.ranking.mood import DESCRIPTIONS, MoodIndex, MoodProvider
from movie_rag.ranking.mood_categories import CATEGORIES, mood_intent
from movie_rag.recommender import Recommender
from movie_rag.retrieval import RetrievalResult
from rag.v1 import rag_pb2 as pb
from scripts.prepare_mood import prepare

AXES = np.eye(20, E5Encoder.DIMENSION, dtype=np.float32)
DARK, FAST = AXES[6], AXES[16]
MIXED = (DARK + FAST) / np.sqrt(2.0)
POOL = [Candidate(Movie(i, str(i)), rrf_score=1.0) for i in (7, 2, 9)]


class Encoder:
    def __init__(self) -> None:
        self.queries = []
        self.vector = MIXED.tolist()
        self.documents = 0

    def encode_query(self, text: str) -> list[float]:
        self.queries.append(text)
        return self.vector

    def encode_documents(self, texts: list[str]) -> list[list[float]]:
        assert texts == DESCRIPTIONS and len(set(texts)) == 20
        self.documents += 1
        return AXES.tolist()


class Pipeline:
    def search(self, query: str, *, filters: Filters, candidate_limit: int, strategy: SearchStrategy) -> RetrievalResult:
        return RetrievalResult(POOL.copy(), strategy)


@pytest.fixture
def catalog(tmp_path: Path) -> tuple[Path, MoodIndex, Encoder]:
    csv = tmp_path / "movies.csv"
    csv.write_bytes(b"id\n7\n2\n9\n")
    settings = ServiceSettings(
        index=IndexSettings(state_dir=tmp_path, dataset_path=csv, batch_size=2, enabled_vectors={"transformer"}),
        search=SearchSettings(default_strategy="transformer"),
    )
    manifest = dict(
        version=2,
        status="ready",
        config=settings.index_config(),
        catalog={"movie_count": 3, "genres": []},
        dataset_sha256=hashlib.sha256(csv.read_bytes()).hexdigest(),
        vector_schema={"dimension": E5Encoder.DIMENSION, "enabled_vectors": ["transformer"]},
    )
    manifest["index_id"] = fingerprint(manifest)
    (tmp_path / "manifest.json").write_text(json.dumps(manifest))
    np.save(tmp_path / "e5-0.npy", [DARK, FAST])
    np.save(tmp_path / "e5-2.npy", [MIXED])
    encoder = Encoder()
    return prepare(settings, encoder), MoodIndex.from_manifest(manifest), encoder


def test_categories_and_cues() -> None:
    for label, _, _ in CATEGORIES:
        assert mood_intent(label) == (label, 1)
    assert mood_intent("не мрачное, а динамичное") == ("Динамичное", 1)
    assert mood_intent("немного мрачнее") == ("Мрачное", 0.5)


@pytest.mark.parametrize("standardize", [True, False])
def test_mixed_ranking(catalog, standardize: bool) -> None:
    path, index, encoder = catalog
    provider = MoodProvider(path, index, encoder, standardize=standardize)
    path.unlink()
    settings = SearchSettings(rerank=True)
    rec = Recommender(Pipeline(), settings, movie_count=3, features={"mood": provider})
    trace = Diagnostics()
    response = rec.recommend(RecommendRequest("мрачное и динамичное кино"), diagnostics=trace)
    assert [item.movie.movie_id for item in response.items] == [9, 7, 2]
    assert encoder.queries == ["Мрачное и Динамичное"]
    assert trace.ranking.weights["mood"] == 0.2
    assert trace.ranking.pool[0].features["mood"] == pytest.approx(1)
    encoder.vector = DARK.tolist()
    result = provider("слегка мрачное", POOL)
    assert result.weight == 0.1
    assert result.values[7] == pytest.approx(1)
    assert result.values[2] < result.values[9] < result.values[7]
    assert encoder.documents == 1


def test_inactive_and_invalid(catalog) -> None:
    path, index, encoder = catalog
    provider = MoodProvider(path, index, encoder)
    for text in ("про космос", "без романтики", "не хочу мрачное", "про трагические события", "как «Мрачное кино»"):
        assert provider(text, POOL).weight == 0
    assert MoodProvider(path, index, encoder, weight=0)("мрачное", POOL).weight == 0
    assert not encoder.queries
    with pytest.raises(ValueError, match="missing"):
        provider("мрачное", [Candidate(Movie(10, "unknown"))])
    for vector in ([1], [0] * 384, [float("nan")] * 384, [1] * 384):
        encoder.vector = vector
        assert provider("мрачное", POOL).weight == 0


@pytest.mark.parametrize("key", ["revision", "model", "normalization", "descriptions", "index_id", "profiles", "ids", "axes"])
def test_mismatch(catalog, key: str) -> None:
    path, index, encoder = catalog
    with np.load(path) as data:
        arrays = dict(data)
    if key in ("profiles", "axes"):
        arrays[key][0, 0] = np.nan
    elif key == "ids":
        arrays[key][0] = arrays[key][1]
    else:
        arrays[key] = "wrong"
    np.savez(path, **arrays)
    with pytest.raises(ValueError):
        MoodProvider(path, index, encoder)


def test_no_catalog_variance(catalog) -> None:
    path, index, encoder = catalog
    with np.load(path) as data:
        arrays = dict(data)
    arrays["profiles"][:] = 0.75
    np.savez(path, **arrays)
    assert MoodProvider(path, index, encoder)("динамичное", POOL).weight == 0


@pytest.mark.parametrize("missing", [True, False])
def test_incomplete_profiles(catalog, missing: bool) -> None:
    path, index, encoder = catalog
    with np.load(path) as data:
        arrays = dict(data)
    if missing:
        del arrays["profiles"]
    else:
        arrays["profiles"] = arrays["profiles"][:, :-1]
    np.savez(path, **arrays)
    with pytest.raises(ValueError, match="mood"):
        MoodProvider(path, index, encoder)


@pytest.mark.parametrize("fields", [{"mood_weight": -1}, {"mood_weight": float("nan")}, {"mood_standardize": "false"}])
def test_invalid_mood_settings(fields) -> None:
    with pytest.raises(ValueError):
        SearchSettings(**fields)


@pytest.mark.parametrize(
    "rerank,weight,standardize", [(False, 0.2, True), (True, 0, True), (True, 0.3, False), (True, 0.3, True)]
)
def test_build_mood_provider(catalog, tmp_path, monkeypatch, rerank, weight, standardize) -> None:
    path, _, encoder = catalog
    if not (rerank and weight):
        path.unlink()
    settings = ServiceSettings(
        index=IndexSettings(state_dir=tmp_path, enabled_vectors={"transformer"}),
        search=SearchSettings(default_strategy="transformer", rerank=rerank, mood_weight=weight, mood_standardize=standardize),
    )
    monkeypatch.setattr("movie_rag.main.verify_index", Mock())
    monkeypatch.setattr("movie_rag.main.RetrievalPipeline", Mock(return_value=Pipeline()))
    monkeypatch.setattr(E5Encoder, "__init__", lambda self, **kwargs: None)
    encoder.vector = DARK.tolist()
    monkeypatch.setattr(E5Encoder, "encode_query", encoder.encode_query)
    journal = tmp_path / "ranking.jsonl"
    monkeypatch.setenv("MOVIE_RAG_RANKING_PATH", str(journal))
    handler = build_handler(settings, tmp_path / "manifest.json", Mock())
    context = Mock()
    context.time_remaining.return_value = None
    context.invocation_metadata.return_value = [("x-request-id", "mood-test")]
    result = handler.Recommend(pb.RecommendRequest(query="мрачное", disable_llm=True), context)
    assert result.items
    ranking = json.loads(journal.read_text(encoding="utf-8"))
    if rerank and weight:
        assert ranking["weights"]["mood"] == pytest.approx(weight)
        scores = {row["movie_id"]: row["features"]["mood"] for row in ranking["candidates"]}
        assert scores[7] == pytest.approx(1)
        if standardize:
            assert scores[2] < -0.9
        else:
            assert scores[2] == pytest.approx(-1 / 19)
    else:
        assert "mood" not in ranking["weights"]
        assert not encoder.queries
