import hashlib
from unittest.mock import Mock

import pytest

from movie_rag.config import SearchSettings
from movie_rag.models import Filters, Genre, Movie, RecommendRequest, SearchHit
from movie_rag.movie_titles import MovieExamples, MovieTitles
from movie_rag.query import prepare_query
from movie_rag.recommender import Recommender
from movie_rag.retrieval import RetrievalPipeline


@pytest.fixture
def titles(tmp_path):
    path = tmp_path / "catalog.csv"
    path.write_text(
        """id,title,original_title,release_date
1,Останься,Stay,2005-01-01
2,Останься,Stay,2025-01-01
3,Остров проклятых,Shutter Island,2010-01-01
4,Донни Дарко,Donnie Darko,2001-01-01
5,Комедия,Comedy,
6,Оно,It,
7,"Ты, я и он",Three,
8,Мюзикл,Musical,
""",
        encoding="utf8",
    )
    return MovieTitles.from_csv(path, dataset_sha256=hashlib.sha256(path.read_bytes()).hexdigest())


@pytest.mark.parametrize(
    ("query", "text", "positive", "excluded"),
    [
        ("Донни Дарко", "", (4,), set()),
        ("что-то похожее на «Останься» (2005)", "", (1,), set()),
        ("по типу: (останься 2005), (остров проклятых), (донни дарко)", "", (1, 3, 4), set()),
        ("как Остров проклятых и Донни Дарко без ужасов", "без ужасов", (3, 4), set()),
        ("Stay, 2005 / Останься (2005) + Shutter Island", "", (1, 3), set()),
        ("«Ты, я и он» и Донни Дарко", "", (7, 4), set()),
        ("Оно и Остров проклятых, Останься", "Оно Останься", (3,), set()),
        ("комедия как Stay 2005 и «Неведомое», но без ужасов", "комедия и «Неведомое» но без ужасов", (1,), set()),
        ("Остров проклятых, не как Stay 2005 и Донни Дарко", "", (3,), {1, 4}),
        ("Остров проклятых, Донни Дарко, но кроме Shutter Island", "", (4,), {3}),
        ("Донни Дарко не предлагать", "", (), {4}),
        ("как «Остров проклятых», но не мюзикл", "не мюзикл", (3,), set()),
        ("смотрел «Донни Дарко» (не вчера)", "смотрел (не вчера)", (4,), set()),
    ],
)
def test_examples(titles, query, text, positive, excluded):
    assert titles.extract(query) == MovieExamples(text, positive, frozenset(excluded))


@pytest.mark.parametrize("query", ["комедия, но не мюзикл", "Оно и Останься", "как Stay 1995", "Донни Дарков и другие"])
def test_no_confident_id_keeps_original_query(titles, query):
    assert titles.extract(query) == MovieExamples(query)


def hits(*ids):
    return [SearchHit(Movie(i, str(i), genres=[Genre({10: 27, 11: 35}.get(i, 18), "genre")]), 1.0) for i in ids]


@pytest.mark.parametrize("strategy", ["bm25", "transformer", "hybrid"])
def test_shared_neighbor_wins_and_repeats_do_not_change_ranks(titles, strategy):
    store = Mock()
    store.search_similar.side_effect = lambda key, **kwargs: hits(key, 12, 10 if key == 1 else 11)
    pipeline = RetrievalPipeline(None, None, store, movie_titles=titles)
    filters = Filters(year_from=2000)
    for query in ["Stay 2005, Остров проклятых", "Stay 2005, Останься 2005, Остров проклятых"]:
        result = pipeline.search(query, filters=filters, candidate_limit=3, strategy=strategy)
        assert [c.movie.movie_id for c in result.candidates] == [12, 1, 3]
        assert [c.args[0] for c in store.search_similar.call_args_list] == [1, 3] * (2 if strategy == "hybrid" else 1)
        for call in store.search_similar.call_args_list:
            assert call.kwargs["filters"] == filters and call.kwargs["limit"] == 3
        store.reset_mock()


@pytest.mark.parametrize("rerank", [False, True])
def test_bind_before_exclusions_and_genre_ranking(titles, rerank):
    store, dense = Mock(), Mock()
    store.search_similar.return_value = hits(1, 3, 4, 10, 12, 11)
    store.search_dense.return_value = hits(4, 10, 12, 11)
    pipeline = RetrievalPipeline(None, dense, store, movie_titles=titles)
    query = "Посоветуйте комедию как Stay 2005 и Остров проклятых, но не как Донни Дарко, без ужасов"
    settings = SearchSettings(genre_preferences=True, query_preparer=True, movie_titles=True, exclusions=True, rerank=rerank)
    service = Recommender(pipeline, settings, movie_count=100, query_preparer=prepare_query)
    result = service.recommend(RecommendRequest(query, limit=4, strategy="transformer", disable_llm=True))
    # Keep both references (1, 3), exclude the vetoed movie (4) and horror (10).
    assert [item.movie.movie_id for item in result.items] == [11, 12, 1, 3]
    assert [call.args[0] for call in store.search_similar.call_args_list] == [1, 3]
    dense.encode_query.assert_called_once_with("комедию")


def test_negative_only_never_searches_by_example(titles):
    store, dense = Mock(), Mock()
    store.search_dense.return_value = hits(4, 10)
    pipeline = RetrievalPipeline(None, dense, store, movie_titles=titles)
    result = pipeline.search("не как Донни Дарко", filters=Filters(), candidate_limit=1, strategy="transformer")
    store.search_similar.assert_not_called()
    dense.encode_query.assert_called_once_with("фильм")
    assert [c.movie.movie_id for c in result.candidates] == [10]


def test_mixed_request_uses_unknown_title_as_text_and_keeps_namesakes(titles):
    store, dense = Mock(), Mock()
    store.search_similar.return_value = hits(3, 4, 1, 2)
    store.search_dense.return_value = hits(3, 4, 2, 1)
    pipeline = RetrievalPipeline(None, dense, store, movie_titles=titles)
    settings = SearchSettings(genre_preferences=True, query_preparer=True)
    service = Recommender(pipeline, settings, movie_count=100, query_preparer=prepare_query)
    query = "Посоветуйте как Остров проклятых, Донни Дарко, Останься и «Неизвестный фильм»"
    result = service.recommend(RecommendRequest(query, limit=4, strategy="transformer", disable_llm=True))
    assert [item.movie.movie_id for item in result.items] == [3, 4, 1, 2]
    assert [call.args[0] for call in store.search_similar.call_args_list] == [3, 4]
    dense.encode_query.assert_called_once_with("Останься и «Неизвестный фильм»")
