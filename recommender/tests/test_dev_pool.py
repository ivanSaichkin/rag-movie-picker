import hashlib
import json
import socket

import pytest
from pydantic import ValidationError

from movie_rag.config import SearchSettings
from movie_rag.models import Filters, Genre, Movie, SearchHit
from movie_rag.movie_titles import MovieTitles
from movie_rag.query import prepare_query
from movie_rag.ranking.weighted import Feature
from movie_rag.recommender import Recommender
from movie_rag.retrieval import RetrievalPipeline
from scripts import dev_pool
from scripts.dev_pool import Case, Snapshot, collect_case, export, load, run_case, save, verify

SETTINGS = SearchSettings(
    query_preparer=True,
    movie_titles=True,
    genre_preferences=True,
    exclusions=True,
    rerank=True,
    min_candidates=5,
    candidate_multiplier=1,
    quality_weight=2,
    popularity_weight=1,
    mood_weight=1,
)


class FixturePipeline(RetrievalPipeline):
    def __init__(self, count: int) -> None:
        super().__init__(None, None, None, movie_titles=MovieTitles())
        self.count = count

    def _search_branch(self, examples, filters, limit, *, sparse):
        ids = range(1, self.count + 1) if sparse else range(6, 6 + self.count)
        if filters.genre_ids == [18]:
            ids = [11]
        return [SearchHit(Movie(i, str(i), genres=[Genre(18, "Драма") if i == 11 else Genre(35, "Комедия")]), 1 / i) for i in ids]


def fixture_case(count: int, query: str = "космос") -> Case:
    def signal(query, pool):
        return Feature(2, {c.movie.movie_id: float(c.movie.movie_id == 2) for c in pool})

    def inactive(query, pool):
        return Feature(0, {c.movie.movie_id: 0 for c in pool})

    rec = Recommender(
        FixturePipeline(count),
        SETTINGS,
        movie_count=75000,
        query_preparer=prepare_query,
        features={"quality": signal, "mood": inactive, "popularity": inactive},
    )
    case = collect_case(rec, "sample", query, Filters(year_from=1990))
    return Case.model_validate_json(case.model_dump_json())


def ids(case: Case, **weights: float) -> list[int]:
    settings = SearchSettings(**(SETTINGS.model_dump() | weights))
    return [i.movie.movie_id for i in run_case(case, settings).items]


@pytest.mark.parametrize("count,warning", [(0, "NO_MATCHES"), (2, "FEWER_RESULTS"), (5, None)])
def test_round_trip_without_network(monkeypatch, count, warning):
    monkeypatch.setattr(socket, "socket", lambda *a, **kw: pytest.fail("network access"))
    case = fixture_case(count)
    verify(case, SETTINGS)
    assert ids(case) == case.selected
    assert case.warnings == ([warning] if warning else [])


def test_tail_reenters_and_quality_can_be_disabled():
    case = fixture_case(5)
    assert case.selected == [2, 1, 6, 7, 3]
    assert ids(case, quality_weight=0) == [1, 6, 2, 7, 3]
    assert ids(case, rrf_e5_weight=2) == [6, 7, 8, 9, 10]
    case.searches[0].e5.hits.pop()
    with pytest.raises(ValueError, match="branch"):
        verify(case, SETTINGS)


def test_genre_retry_and_ablation():
    case = fixture_case(5, "комедия или драма")
    verify(case, SETTINGS)
    assert case.selected[:2] == [2, 11]
    assert 11 not in ids(case, genre_weight=0)
    case.searches.pop()
    with pytest.raises(ValueError, match="genre"):
        verify(case, SETTINGS)


def test_reject_incompatible_inputs():
    case = fixture_case(2)
    raw = case.model_dump()
    del raw["entries"][0]["mood"]
    with pytest.raises(ValidationError, match="mood"):
        Case.model_validate(raw)
    case.trace.version = "weighted-v2"
    with pytest.raises(ValueError, match="version"):
        verify(case, SETTINGS)


def test_snapshot_contract(tmp_path, monkeypatch):
    case = fixture_case(2)
    cases = [case.model_copy(update={"query_id": str(i)}) for i in range(30)]
    dev = tmp_path / "dev.jsonl"
    dev.write_text("\n".join(c.model_dump_json(include={"query_id", "query", "filters"}) for c in cases), encoding="utf8")
    monkeypatch.setattr(dev_pool, "DEV", dev)
    path = tmp_path / "pool.json"
    snapshot = Snapshot(
        version="dev-hybrid-weighted-v1",
        index_id="a" * 64,
        dataset_sha256="b" * 64,
        dev_sha256=hashlib.sha256(dev.read_bytes()).hexdigest(),
        movie_count=75000,
        genres=[],
        search=SETTINGS,
        cases=cases,
    )
    save(snapshot, path)
    restored = load(path)
    assert export(restored, quality=0)["requests"][0]["items"][0]["movie_id"] == 1
    with pytest.raises(ValueError, match="collection"):
        export(restored, rrf_k=90)
    raw = json.loads(path.read_bytes())
    raw["snapshot"]["index_id"] = "c" * 64
    path.write_text(json.dumps(raw), encoding="utf8")
    with pytest.raises(ValueError, match="checksum"):
        load(path)
