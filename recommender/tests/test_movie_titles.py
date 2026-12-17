import hashlib
from unittest.mock import Mock

import pytest

from movie_rag.models import Filters, Movie, SearchHit
from movie_rag.movie_titles import MovieTitles
from movie_rag.retrieval import RetrievalPipeline


@pytest.fixture
def titles(tmp_path):
    path = tmp_path / "movies.csv"
    path.write_text(
        """id,title,original_title,release_date
8066,Останься,Stay,2005-09-24
1547527,Останься,Stay,2025-10-07
103,Таксист,Taxi Driver,1976-02-09
437068,Таксист,택시운전사,2017-08-02
346364,Оно,It,2017-09-06
5,Как приручить дракона,,2010-03-18
141,Донни Дарко,Donnie Darko,
""",
        encoding="utf-8-sig",
    )
    return MovieTitles.from_csv(path, dataset_sha256=hashlib.sha256(path.read_bytes()).hexdigest())


def test_dataset_must_match_manifest(tmp_path):
    path = tmp_path / "movies.csv"
    path.write_text("id,title\n1,Movie\n")
    with pytest.raises(ValueError, match="manifest"):
        MovieTitles.from_csv(path, dataset_sha256="wrong")


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("Как приручить дракона 2010", 5),
        ("Останься 2005", 8066),
        ("что-то похожее на «Останься» (2005)", 8066),
        ("по типу: (Stay 2005)", 8066),
        ("как Таксист 1976 года", 103),
        ("Taxi Driver", 103),
        ("ДОННИ   ДАРКО", 141),
        ("«Оно»", 346364),
        ("Таксист", None),
        ("как «Таксист»", None),
        ("Останься", None),
        ("Stay 1999", None),
        ("оно", None),
        ("пусть оно будет весёлым", None),
        ("не как Донни Дарко", None),
        ("без «Донни Дарко»", None),
        ("как Донни Дарков", None),
        ("как Донни Дарко, но веселее", None),
        ("неизвестное название", None),
    ],
)
def test_titles(titles, query, expected):
    assert titles.resolve(query) == expected


class SimilarStore:
    def __init__(self, failed):
        self.failed = failed

    def search_similar(self, movie_id, *, sparse, filters, limit):
        assert movie_id == 8066 and limit == 2
        assert filters == Filters(year_from=1990)
        if sparse in self.failed:
            raise ConnectionError
        ids = [8066, 1, 2] if sparse else [2, 8066, 1]
        return [SearchHit(Movie(i, str(i)), 1.0) for i in ids[:limit]]


@pytest.mark.parametrize("failed,used", [(set(), "hybrid"), ({True}, "transformer"), ({False}, "bm25")])
def test_named_movie_stays_eligible_even_when_degraded(titles, failed, used):
    pipeline = RetrievalPipeline(None, None, SimilarStore(failed), movie_titles=titles)
    result = pipeline.search("Stay 2005", filters=Filters(year_from=1990), candidate_limit=2, strategy="hybrid")
    assert len(result.candidates) == 2
    assert 8066 in {c.movie.movie_id for c in result.candidates}
    assert result.strategy_used == used
    assert [w.code for w in result.warnings] == ["RETRIEVAL_DEGRADED"] * len(failed)
    if not failed:
        assert result.candidates[0].bm25_rank == 1
        assert result.candidates[1].e5_rank == 1


def test_failed_similarity_is_not_an_empty_result(titles):
    pipeline = RetrievalPipeline(None, None, SimilarStore({True, False}), movie_titles=titles)
    with pytest.raises(RuntimeError, match="Both"):
        pipeline.search("Stay 2005", filters=Filters(year_from=1990), candidate_limit=2, strategy="hybrid")


@pytest.mark.parametrize("query", ["Таксист", "оно", "нет совпадения"])
def test_unresolved_example_keeps_text_and_all_ids(titles, query):
    dense, store = Mock(), Mock()
    store.search_dense.return_value = [SearchHit(Movie(i, query), 0.7) for i in (103, 437068)]
    pipeline = RetrievalPipeline(None, dense, store, movie_titles=titles)
    result = pipeline.search(query, filters=Filters(), candidate_limit=2, strategy="transformer")
    dense.encode_query.assert_called_once_with(query)
    store.search_similar.assert_not_called()
    assert [c.movie.movie_id for c in result.candidates] == [103, 437068]
