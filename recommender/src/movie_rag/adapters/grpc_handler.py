import logging
import os
from dataclasses import asdict
from pathlib import Path
from time import monotonic
from uuid import uuid4

import grpc

from movie_rag.adapters.impressions import ImpressionJournal, RankingJournal
from movie_rag.adapters.storage import MovieReader
from movie_rag.diagnostics import Diagnostics
from movie_rag.models import Filters, RecommendRequest, RecommendResponse
from movie_rag.recommender import InvalidRecommendationRequest, Recommender
from rag.v1 import rag_pb2 as pb
from rag.v1 import rag_pb2_grpc as rpc

logger = logging.getLogger(__name__)


def request_from_proto(request: pb.RecommendRequest) -> RecommendRequest:
    filters = request.filters
    return RecommendRequest(
        query=request.query,
        limit=request.limit if request.HasField("limit") else None,
        strategy=request.strategy if request.HasField("strategy") else None,
        candidate_limit=request.candidate_limit if request.HasField("candidate_limit") else None,
        generate_explanations=request.generate_explanations if request.HasField("generate_explanations") else None,
        disable_llm=request.disable_llm,
        filters=Filters(
            genre_ids=list(filters.genre_ids),
            year_from=filters.year_from if filters.HasField("year_from") else None,
            year_to=filters.year_to if filters.HasField("year_to") else None,
            min_rating=filters.min_rating if filters.HasField("min_rating") else None,
        ),
    )


def response_to_proto(response: RecommendResponse) -> pb.RecommendResponse:
    return pb.RecommendResponse(
        mode=response.mode,
        strategy_used=response.strategy_used,
        items=[asdict(item) for item in response.items],
        warnings=[asdict(warning) for warning in response.warnings],
        explanation=response.explanation,
    )


class RagHandler(rpc.RagServiceServicer):
    def __init__(
        self, recommender: Recommender, catalog: pb.Catalog, movie_reader: MovieReader, *, timeout_seconds: float = 60
    ) -> None:
        self._recommender = recommender
        self._catalog = catalog
        self._movie_reader = movie_reader
        self._genre_ids = {genre.id for genre in catalog.genres}
        self._timeout_seconds = timeout_seconds
        path = os.getenv("MOVIE_RAG_IMPRESSIONS_PATH")
        ranking_path = os.getenv("MOVIE_RAG_RANKING_PATH")
        if path and ranking_path and Path(path).resolve() == Path(ranking_path).resolve():
            raise ValueError("Impressions and ranking traces require separate files")
        self._journal = ImpressionJournal(Path(path)) if path else None
        self._rankings = RankingJournal(Path(ranking_path)) if ranking_path else None

    def GetCatalog(self, request: pb.GetCatalogRequest, context: grpc.ServicerContext) -> pb.Catalog:
        return self._catalog

    def GetMovie(self, request: pb.GetMovieRequest, context: grpc.ServicerContext) -> pb.Movie:
        if request.movie_id <= 0:
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, "Movie ID must be positive")
        started = monotonic()
        self._check_context(context, started)
        try:
            movie = self._movie_reader.get_movie(request.movie_id)
        except OSError:
            logger.warning("Movie lookup unavailable, movie_id=%d", request.movie_id, exc_info=True)
            context.abort(grpc.StatusCode.UNAVAILABLE, "Movie storage unavailable")
        except Exception:
            logger.exception("Movie lookup failed, movie_id=%d", request.movie_id)
            context.abort(grpc.StatusCode.INTERNAL, "Internal service error")
        self._check_context(context, started)
        if movie is None:
            context.abort(grpc.StatusCode.NOT_FOUND, "Movie not found")
        return pb.Movie(**asdict(movie))

    def Recommend(self, request: pb.RecommendRequest, context: grpc.ServicerContext) -> pb.RecommendResponse:
        started = monotonic()
        request_id = dict(context.invocation_metadata()).get("x-request-id", "")
        self._check_context(context, started)
        trace = Diagnostics() if self._journal or self._rankings else None
        try:
            response = self._recommend(request, context, started, trace)
        except InvalidRecommendationRequest as exc:
            context.abort(grpc.StatusCode.INVALID_ARGUMENT, str(exc))
        except (OSError, RuntimeError) as exc:
            logger.warning("Search unavailable, request_id=%r", request_id, exc_info=exc)
            context.abort(grpc.StatusCode.UNAVAILABLE, "Search unavailable")
        except Exception:
            logger.exception("Recommendation failed, request_id=%r", request_id)
            context.abort(grpc.StatusCode.INTERNAL, "Internal service error")
        self._check_context(context, started)
        if trace is not None:
            trace.timings_ms["rag_total"] = (monotonic() - started) * 1000
            self._record_journals(request, response, trace, request_id)
        logger.info("Recommend request_id=%r mode=%s elapsed_ms=%.0f", request_id, response.mode, (monotonic() - started) * 1000)
        return response

    def _record_journals(
        self, request: pb.RecommendRequest, response: pb.RecommendResponse, trace: Diagnostics, request_id: str
    ) -> None:
        # Go may reuse an incoming request ID. Keep a per-call ID local to the two journals.
        recommendation_id = str(uuid4())
        movie_ids = [item.movie.movie_id for item in response.items]
        if self._journal and movie_ids:
            try:
                self._journal.record(
                    recommendation_id,
                    request_from_proto(request),
                    trace,
                    request_id=request_id,
                    mode=response.mode,
                    strategy=response.strategy_used,
                    movie_ids=movie_ids,
                )
            except Exception:
                logger.exception("Impression write failed, request_id=%r", request_id)
        if self._rankings:
            try:
                self._rankings.record(
                    recommendation_id,
                    trace,
                    request_id=request_id,
                    mode=response.mode,
                    strategy=response.strategy_used,
                    movie_ids=movie_ids,
                    warnings=[warning.code for warning in response.warnings],
                )
            except Exception:
                logger.exception("Ranking write failed, request_id=%r", request_id)

    def InspectRecommendation(self, request: pb.RecommendRequest, context: grpc.ServicerContext) -> pb.RecommendationInspection:
        started = monotonic()
        self._check_context(context, started)
        trace = Diagnostics()
        inspection = pb.RecommendationInspection()
        try:
            inspection.response.CopyFrom(self._recommend(request, context, started, trace))
        except InvalidRecommendationRequest as exc:
            inspection.error_code = "INVALID_ARGUMENT"
            inspection.error_message = str(exc)
        except (OSError, RuntimeError):
            inspection.error_code = "UNAVAILABLE"
            inspection.error_message = "Search unavailable"
        self._check_context(context, started)
        trace.timings_ms["rag_total"] = (monotonic() - started) * 1000
        inspection.diagnostics.CopyFrom(
            pb.RequestDiagnostics(
                requested_candidate_limit=trace.requested_candidate_limit,
                candidates=[
                    pb.DiagnosticCandidate(
                        movie=pb.Movie(**asdict(c.movie)), score=c.rrf_score or c.bm25_score or c.e5_score or 0
                    )
                    for c in trace.candidates
                ],
                llm_candidate_ids=trace.llm_candidate_ids,
                llm_calls=[asdict(call) for call in trace.llm_calls],
                timings_ms=trace.timings_ms,
            )
        )
        return inspection

    def _recommend(
        self, request: pb.RecommendRequest, context: grpc.ServicerContext, started: float, diagnostics: Diagnostics | None = None
    ) -> pb.RecommendResponse:
        domain_request = request_from_proto(request)
        self._validate_filters_and_strategy(domain_request)

        def time_remaining() -> float:
            if not context.is_active():
                return 0
            remaining = self._timeout_seconds - (monotonic() - started)
            grpc_remaining = context.time_remaining()
            return min(remaining, grpc_remaining) if grpc_remaining is not None else remaining

        return response_to_proto(
            self._recommender.recommend(domain_request, diagnostics=diagnostics, time_remaining=time_remaining)
        )

    def _validate_filters_and_strategy(self, request: RecommendRequest) -> None:
        if request.strategy is not None and request.strategy not in self._catalog.available_strategies:
            raise InvalidRecommendationRequest("Strategy unavailable for this index")
        filters = request.filters
        if not self._genre_ids.issuperset(filters.genre_ids):
            raise InvalidRecommendationRequest("Unknown genre")
        year_from = filters.year_from if filters.year_from is not None else 1
        year_to = filters.year_to if filters.year_to is not None else 9999
        if not 1 <= year_from <= year_to <= 9999:
            raise InvalidRecommendationRequest("Invalid year range")
        if filters.min_rating is not None and not 0 <= filters.min_rating <= 10:
            raise InvalidRecommendationRequest("Invalid min_rating")

    def _check_context(self, context: grpc.ServicerContext, started: float) -> None:
        remaining = context.time_remaining()
        if (remaining is not None and remaining <= 0) or monotonic() - started >= self._timeout_seconds:
            context.abort(grpc.StatusCode.DEADLINE_EXCEEDED, "Request deadline exceeded")
        if not context.is_active():
            context.abort(grpc.StatusCode.CANCELLED, "Request cancelled")
