from unittest.mock import create_autospec

import pytest

from movie_rag.config import SearchSettings
from movie_rag.models import Candidate, Filters, Movie, RecommendRequest
from movie_rag.query import prepare_query
from movie_rag.ranking.llm_ranker import LLMRanker, RankingResult
from movie_rag.recommender import Recommender
from movie_rag.retrieval import RetrievalPipeline, RetrievalResult


@pytest.mark.parametrize(
    ("short", "long"),
    [
        ("про космос", "Добрый вечер! Посоветуйте, пожалуйста, мне фильм про космос"),
        ("трилер без крови", "Помоветуйте фильмоы\n\nпосоветуйте трилер без крови"),
        ("хоррор, но не слэшер", "Посоветуйте хоррор\n\nПосоветуйте хоррор, но не слэшер"),
        ("комедию. Без пошлости.", "Хочу посмотреть комедию. Без пошлости. Заранее спасибо!"),
        ("как «Дюна» (1984), не 2021", "Можете посоветовать кино как «Дюна» (1984), не 2021"),
        ('вроде "12" или «1+1», рейтинг от 7.5', 'Подскажите фильм вроде "12" или «1+1», рейтинг от 7.5'),
        ("фильм-нуар", "Пожалуйста, посоветуйте фильм-нуар"),
        ("фильм или сериал", "Посоветуйте фильм или сериал"),
        ("Фильм, фильм, фильм", "Посоветуйте Фильм, фильм, фильм"),
        ("«Кино\nПосоветуйте фильм»", "Посоветуйте «Кино\nПосоветуйте фильм»"),
        ("Тора! Тора! Тора!", "Посоветуйте, посоветуйте Тора! Тора! Тора!"),
    ],
)
def test_conversational_request_matches_short_form(short: str, long: str) -> None:
    assert prepare_query(long) == prepare_query(short) == short


@pytest.mark.parametrize(
    "query",
    [
        "Посоветуйте, пожалуйста, фильм!",
        "Помоветуйте фильмы\nПосоветуйте кино",
        "Посоветуйте ...",
        "Не посоветуйте мне комедию",
        "Ищу друга на конец света",
        "Фильм, фильм, фильм",
        "«Посоветуйте кино»",
        "2001: Космическая одиссея",
        "Не смотрите наверх",
        "Брат 2",
    ],
)
def test_preserves_titles_negation_and_empty_cleanup(query: str) -> None:
    assert prepare_query(query) == query


@pytest.mark.parametrize("strategy", ["bm25", "transformer", "hybrid"])
@pytest.mark.parametrize("enabled", [False, True])
def test_preparation_only_changes_retrieval_text(strategy: str, enabled: bool) -> None:
    pipeline = create_autospec(RetrievalPipeline, instance=True)
    pipeline.search.return_value = RetrievalResult([Candidate(Movie(1, "A"))], strategy)
    ranker = create_autospec(LLMRanker, instance=True)
    ranker.rank.return_value = RankingResult(assessments=[], explanation="Нет совпадений")
    service = Recommender(
        pipeline, SearchSettings(), movie_count=100, ranker=ranker, query_preparer=prepare_query if enabled else None
    )
    query = "Посоветуйте фильм про джаз, не мюзикл"
    filters = Filters(genre_ids=[18], year_from=1990, year_to=2015, min_rating=7.5)
    request = RecommendRequest(query, filters=filters, strategy=strategy, limit=5, generate_explanations=True)

    service.recommend(request)

    pipeline.search.assert_called_once_with(
        "про джаз, не мюзикл" if enabled else query, filters=Filters([18], 1990, 2015, 7.5), candidate_limit=30, strategy=strategy
    )
    assert ranker.rank.call_args.args[:2] == (query, filters)
    assert request.query == query
