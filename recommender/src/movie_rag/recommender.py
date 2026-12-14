from collections.abc import Callable
from time import monotonic

from movie_rag.config import SearchSettings
from movie_rag.diagnostics import Diagnostics
from movie_rag.models import Recommendation, RecommendRequest, RecommendResponse, Warning
from movie_rag.ranking.llm_ranker import LLMRanker, RankingResult, RankingUnavailable
from movie_rag.retrieval import RetrievalPipeline, RetrievalResult


class InvalidRecommendationRequest(ValueError):
    """The caller supplied invalid recommendation parameters."""


class Recommender:
    """Recommend movies based on a text query and explicit filters."""

    def __init__(
        self,
        retrieval_pipeline: RetrievalPipeline,
        settings: SearchSettings,
        *,
        movie_count: int,
        ranker: LLMRanker | None = None,
        query_preparer: Callable[[str], str] | None = None,
    ) -> None:
        if movie_count < 0:
            raise ValueError("movie_count must be nonnegative")
        self._retrieval_pipeline = retrieval_pipeline
        self._settings = settings
        self._movie_count = movie_count
        self._ranker = ranker
        self._query_preparer = query_preparer

    def recommend(
        self,
        request: RecommendRequest,
        *,
        diagnostics: Diagnostics | None = None,
        time_remaining: Callable[[], float] | None = None,
    ) -> RecommendResponse:
        query = request.query.strip()
        if not 1 <= len(query) <= 1000:
            raise InvalidRecommendationRequest("query must contain between 1 and 1000 characters")

        limit = self._settings.default_results if request.limit is None else request.limit
        if not 1 <= limit <= self._settings.max_results:
            raise InvalidRecommendationRequest(f"limit must be between 1 and {self._settings.max_results}")

        strategy = self._settings.default_strategy if request.strategy is None else request.strategy
        if strategy not in ("bm25", "transformer", "hybrid"):
            raise InvalidRecommendationRequest(f"Unknown search strategy: {strategy}")

        candidate_limit = self._candidate_limit(limit, request.candidate_limit)
        started = monotonic()
        if diagnostics is not None:
            diagnostics.requested_candidate_limit = request.candidate_limit or candidate_limit
        search_query = query if self._query_preparer is None else self._query_preparer(query)
        result = self._retrieval_pipeline.search(
            search_query,
            filters=request.filters,
            candidate_limit=candidate_limit,
            strategy=strategy,
        )
        if diagnostics is not None:
            diagnostics.candidates = result.candidates
            diagnostics.timings_ms["retrieval"] = (monotonic() - started) * 1000
        warnings = result.warnings.copy()
        if not result.candidates:
            warnings.append(Warning(code="NO_MATCHES", message="Подходящие фильмы не найдены."))
            return RecommendResponse(
                mode="empty",
                strategy_used=result.strategy_used,
                warnings=warnings,
                explanation="По вашему запросу с заданными фильтрами фильмы не найдены.",
                has_matches=False,
            )

        generate = (
            self._settings.generate_explanations if request.generate_explanations is None else request.generate_explanations
        )
        if self._ranker is not None and generate and not request.disable_llm:
            try:
                ranking = self._ranker.rank(
                    query,
                    request.filters,
                    result.candidates,
                    limit,
                    diagnostics=diagnostics,
                    timeout=time_remaining() if time_remaining else None,
                )
            except RankingUnavailable:
                warnings.append(Warning(code="GENERATION_UNAVAILABLE", message="Возвращены результаты поиска без оценки модели."))
            else:
                return self._ranked_response(result, ranking, limit)

        items = [Recommendation(movie=candidate.movie) for candidate in result.candidates[:limit]]
        if len(items) < limit:
            warnings.append(Warning(code="FEWER_RESULTS", message="Найдено меньше фильмов, чем запрошено."))
        return RecommendResponse(mode="retrieval_only", strategy_used=result.strategy_used, items=items, warnings=warnings)

    @staticmethod
    def _ranked_response(result: RetrievalResult, ranking: RankingResult, limit: int) -> RecommendResponse:
        warnings = result.warnings.copy()
        if len(ranking.assessments) < len(result.candidates):
            warnings.append(Warning(code="CONTEXT_LIMIT", message="Часть кандидатов не поместилась в контекст модели."))
        has_matches = any(item.relevance == 1 for item in ranking.assessments)
        grade = 1 if has_matches else 0
        selected = [item.movie_id for item in ranking.assessments if item.relevance == grade][:limit]
        movies = {candidate.movie.movie_id: candidate.movie for candidate in result.candidates}
        if not has_matches:
            warnings.append(Warning(code="NO_RELEVANT_MATCHES", message="Среди оценённых фильмов нет подтверждённых совпадений."))
        if not selected:
            warnings.append(Warning(code="NO_MATCHES", message="Подходящие фильмы не найдены."))
        elif len(selected) < limit:
            warnings.append(Warning(code="FEWER_RESULTS", message="Найдено меньше фильмов, чем запрошено."))
        return RecommendResponse(
            mode="generated" if selected else "empty",
            strategy_used=result.strategy_used,
            items=[Recommendation(movie=movies[movie_id]) for movie_id in selected],
            warnings=warnings,
            explanation=ranking.explanation,
            has_matches=has_matches,
        )

    def _candidate_limit(self, limit: int, requested: int | None) -> int:
        settings = self._settings
        if requested is None:
            requested = max(settings.min_candidates, settings.candidate_multiplier * limit)
        elif not limit <= requested <= settings.max_candidates:
            raise InvalidRecommendationRequest("candidate_limit must be between limit and max_candidates")
        return max(1, min(requested, settings.max_candidates, self._movie_count))
