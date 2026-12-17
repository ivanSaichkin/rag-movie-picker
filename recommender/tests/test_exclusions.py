from unittest.mock import Mock, create_autospec

import pytest

from movie_rag.config import SearchSettings
from movie_rag.exclusions import ExclusionPipeline, assess_exclusions, parse_exclusions
from movie_rag.models import Candidate, Filters, Genre, Movie, RecommendRequest, SearchHit, Warning
from movie_rag.query import prepare_query
from movie_rag.recommender import Recommender
from movie_rag.retrieval import RetrievalPipeline, RetrievalResult


@pytest.mark.parametrize(
    ("query", "positive", "count"),
    [
        ("хоррор, только не слэшер", "хоррор", 1),
        ("триллер без крови и насилия с погонями", "триллер с погонями", 2),
        ("Не ужасы, а комедию про космос", "комедию про космос", 1),
        ("Комедия, но без сцен пыток, со счастливым концом", "Комедия, со счастливым концом", 1),
        ("драма без крови, пыток и убийств", "драма", 3),
        ("хоррор без скримеров, но с атмосферой и без расчленёнки", "хоррор с атмосферой", 2),
        ("про джаз. Только не мюзикл, где все поют", "про джаз", 1),
        ("про горы, только не фильм про войну", "про горы", 1),
        ("триллер. Ремейки не предлагайте.", "триллер", 1),
        ("без слэшеров", "фильм", 1),
        ("без крови триллер", "триллер", 1),
        ("не ужасы, комедия", "комедия", 1),
        ("хоррор, где нет сцен насилия", "хоррор", 1),
        ("«Я, но не ты» без крови", "«Я, но не ты»", 1),
        ("«Без лица» без насилия", "«Без лица»", 1),
    ],
)
def test_scope(query: str, positive: str, count: int) -> None:
    parsed = parse_exclusions(query)
    assert parsed.positive == positive
    assert len(parsed.restrictions) == count


@pytest.mark.parametrize("query", ["не только триллер, но и комедия", "жанр не важен", "«Не хочу ужасы»", "Не смотрите наверх"])
def test_unrestricted_query_returns_original_result(query: str) -> None:
    pipeline = create_autospec(RetrievalPipeline, instance=True)
    result = ExclusionPipeline(pipeline).search(query, filters=Filters(), candidate_limit=3, strategy="hybrid")
    assert result is pipeline.search.return_value
    assert pipeline.search.call_args.args == (query,)


def test_recommender_sends_only_positive_text_to_both_encoders_and_reports_shortfall() -> None:
    sparse, dense, store = Mock(), Mock(), Mock()
    hits = [
        SearchHit(Movie(1, "A", genres=[Genre(27, "Horror")]), 1.0),
        SearchHit(Movie(2, "B", genres=[Genre(53, "Thriller")], overview="Есть сцены пыток."), 0.9),
        SearchHit(Movie(3, "C", genres=[Genre(53, "Thriller")]), 0.8),
        SearchHit(Movie(4, "D", genres=[Genre(53, "Thriller")], overview="Без сцен пыток."), 0.7),
    ]
    store.search_sparse.return_value = store.search_dense.return_value = hits
    pipeline = ExclusionPipeline(RetrievalPipeline(sparse, dense, store))
    service = Recommender(pipeline, SearchSettings(), movie_count=100, query_preparer=prepare_query)
    filters = Filters(year_from=1990)
    request = RecommendRequest("Посоветуйте триллер без ужасов и сцен пыток", limit=3, filters=filters)
    response = service.recommend(request)
    for encoder, search in ((sparse, store.search_sparse), (dense, store.search_dense)):
        encoder.encode_query.assert_called_once_with("триллер")
        search.assert_called_once_with(encoder.encode_query.return_value, filters=filters, limit=30)
    assert [item.movie.movie_id for item in response.items] == [4, 3]
    assert [w.code for w in response.warnings] == ["EXCLUSION_UNCERTAIN", "FEWER_RESULTS"]


@pytest.mark.parametrize(
    ("query", "overview", "violated", "penalty"),
    [
        ("без слэшеров", "Классический слэшер о маньяке.", True, 0),
        ("без слэшеров", "Герой — фанат слэшеров.", False, 1),
        ("без слэшеров", "В лесу пропали друзья.", False, 1),
        ("без сцен насилия", "Она пережила насилие в прошлом.", False, 1),
        ("без сцен насилия", "Есть сцены жестокого насилия.", True, 0),
        ("без слэшеров", "Студенты снимают слэшер.", False, 1),
        ("без крови", "Братья по крови.", False, 1),
        ("без крови и насилия", "Фильм без крови и насилия.", False, 0),
        ("без крови и насилия", "Крови нет.", False, 0.5),
        ("без крови", "Без крови в начале, но потом много крови.", True, 0),
        ("без ужасов", "", False, 1),
        ("без неприятных сцен", "", False, 1),
    ],
)
def test_assessment(query: str, overview: str, violated: bool, penalty: float) -> None:
    result = assess_exclusions(Movie(1, "A", overview=overview), parse_exclusions(query).restrictions)
    assert result.violated is violated
    assert result.uncertain is bool(penalty)
    assert result.penalty == penalty


def test_empty_preserves_branch_warning_and_strategy() -> None:
    pipeline = create_autospec(RetrievalPipeline, instance=True)
    pipeline.search.return_value = RetrievalResult(
        [Candidate(Movie(1, "A", genres=[Genre(99, "Slasher")]))], "bm25", [Warning("RETRIEVAL_DEGRADED", "E5")]
    )
    response = Recommender(ExclusionPipeline(pipeline), SearchSettings(), movie_count=1).recommend(
        RecommendRequest("хоррор без слэшеров", limit=1)
    )
    assert response.mode == "empty"
    assert response.strategy_used == "bm25"
    assert [w.code for w in response.warnings] == ["RETRIEVAL_DEGRADED", "NO_MATCHES"]
