from collections.abc import Callable, Mapping
from dataclasses import replace
from time import monotonic
from typing import Protocol, runtime_checkable

from movie_rag.config import SearchSettings
from movie_rag.diagnostics import Diagnostics
from movie_rag.exclusions import ExclusionPipeline, SearchPipeline, parse_exclusions
from movie_rag.genres import GenreGroups, genre_candidate, parse_genres, rank_genres
from movie_rag.models import Candidate, Filters, Recommendation, RecommendRequest, RecommendResponse, Warning
from movie_rag.ranking.llm_ranker import LLMRanker, RankingResult, RankingUnavailable
from movie_rag.ranking.weighted import FeatureProvider, rerank
from movie_rag.retrieval import RetrievalResult


@runtime_checkable
class ExampleBinder(Protocol):
    def bind_examples(self, query: str) -> tuple[SearchPipeline, str]: ...


class InvalidRecommendationRequest(ValueError):
    """The caller supplied invalid recommendation parameters."""


class Recommender:
    """Recommend movies based on a text query and explicit filters."""

    def __init__(
        self,
        retrieval_pipeline: SearchPipeline,
        settings: SearchSettings,
        *,
        movie_count: int,
        ranker: LLMRanker | None = None,
        features: Mapping[str, FeatureProvider] | None = None,
        query_preparer: Callable[[str], str] | None = None,
    ) -> None:
        if movie_count < 0:
            raise ValueError("movie_count must be nonnegative")
        self._retrieval_pipeline = retrieval_pipeline
        self._settings = settings
        self._movie_count = movie_count
        self._features = dict(features or {})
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
        pipeline = self._retrieval_pipeline
        if self._settings.movie_titles and isinstance(pipeline, ExampleBinder):
            # Keep excluded IDs bound to the request before removing negative text.
            pipeline, search_query = pipeline.bind_examples(search_query)
        if self._settings.exclusions:
            parsed = parse_exclusions(search_query)
            pipeline = ExclusionPipeline(pipeline, parsed=parsed, defer_penalty=self._settings.rerank)
            search_query = parsed.positive
        result = pipeline.search(
            search_query,
            filters=request.filters,
            candidate_limit=candidate_limit,
            strategy=strategy,
        )
        groups = parse_genres(search_query) if self._settings.genre_preferences else ()
        if groups:
            result = self._apply_genres(pipeline, result, groups, search_query, request.filters, limit, candidate_limit)
        if self._settings.rerank:
            ranking_started = monotonic()
            ordered = rerank(result.candidates, search_query, groups, limit, self._settings, self._features, diagnostics)
            result = replace(result, candidates=ordered[:candidate_limit])
            if diagnostics is not None:
                diagnostics.timings_ms["rerank"] = (monotonic() - ranking_started) * 1000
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

    def _apply_genres(
        self,
        pipeline: SearchPipeline,
        result: RetrievalResult,
        groups: GenreGroups,
        query: str,
        filters: Filters,
        limit: int,
        candidate_limit: int,
    ) -> RetrievalResult:
        pool = [genre_candidate(item, groups) for item in result.candidates]
        warnings = result.warnings.copy()
        # Narrow the form's OR filter only when the resulting genre implies it.
        if len(groups) > 1 and limit > 1 and (not self._settings.rerank or self._settings.genre_weight):
            for group in groups[:limit]:
                if len(group) != 1 or any(group <= item.matched_genres for item in pool):
                    continue
                genre = next(iter(group))
                if filters.genre_ids and genre not in filters.genre_ids:
                    continue
                try:
                    extra = pipeline.search(
                        query,
                        filters=replace(filters, genre_ids=[genre]),
                        candidate_limit=candidate_limit,
                        strategy=result.strategy_used,
                    )
                except (OSError, RuntimeError):
                    warnings.append(Warning(code="RETRIEVAL_DEGRADED", message="Недоступен дополнительный поиск по жанру."))
                    continue
                warnings.extend(extra.warnings)
                if extra.candidates:
                    item = extra.candidates[0]
                    if all(old.movie.movie_id != item.movie.movie_id for old in pool):
                        pool.append(genre_candidate(item, groups, genre))
        candidates: list[Candidate] = list(pool) if self._settings.rerank else rank_genres(pool, groups, limit)[:candidate_limit]
        return replace(result, candidates=candidates, warnings=warnings)

    @staticmethod
    def _ranked_response(result: RetrievalResult, ranking: RankingResult, limit: int) -> RecommendResponse:
        warnings = result.warnings.copy()
        if (ranking.submitted_count or len(ranking.assessments)) < len(result.candidates):
            warnings.append(Warning(code="CONTEXT_LIMIT", message="Часть кандидатов не поместилась в контекст модели."))
        has_matches = any(item.relevance == 1 for item in ranking.assessments)
        selected = [item.movie_id for grade in (1, 0) for item in ranking.assessments if item.relevance == grade][:limit]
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
            explanation=" ".join(ranking.explanation.split()),
            has_matches=has_matches,
        )

    def _candidate_limit(self, limit: int, requested: int | None) -> int:
        settings = self._settings
        if requested is None:
            requested = max(settings.min_candidates, settings.candidate_multiplier * limit)
        elif not limit <= requested <= settings.max_candidates:
            raise InvalidRecommendationRequest("candidate_limit must be between limit and max_candidates")
        return max(1, min(requested, settings.max_candidates, self._movie_count))
