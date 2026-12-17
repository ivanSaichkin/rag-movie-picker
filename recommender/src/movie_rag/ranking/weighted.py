"""Combine independent request-level features over the eligible retrieval pool."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from math import isfinite
from typing import Protocol

from movie_rag.config import SearchSettings
from movie_rag.diagnostics import CandidateScore, Diagnostics, GenreGroup, RankingTrace
from movie_rag.genres import GenreCandidate, GenreGroups, cover_alternatives
from movie_rag.models import Candidate


@dataclass(frozen=True)
class Feature:
    weight: float
    values: Mapping[int, float]


class FeatureProvider(Protocol):
    def __call__(self, query: str, pool: Sequence[Candidate]) -> Feature:
        """Return a request-specific weight (zero when inactive) and values by movie ID."""
        ...


def _normalize(pool: list[Candidate], k: int) -> list[float]:
    # A single surviving branch has ranks but no fused score.
    scores = []
    for item in pool:
        rank = item.bm25_rank or item.e5_rank
        score = item.rrf_score
        if score is None and rank:
            score = 1 / (k + rank)
        scores.append(score if score is not None and isfinite(score) else 0.0)
    low = min(scores, default=0.0)
    spread = max(scores, default=0.0) - low
    return [(score - low) / spread if spread else 0.0 for score in scores]


def rerank(
    pool: list[Candidate],
    query: str,
    groups: GenreGroups,
    limit: int,
    settings: SearchSettings,
    providers: Mapping[str, FeatureProvider],
    diagnostics: Diagnostics | None = None,
) -> list[Candidate]:
    weights = {
        "retrieval": settings.retrieval_weight,
        "genre": settings.genre_weight if groups else 0.0,
        "exclusion": -settings.exclusion_weight if any(c.exclusion_penalty is not None for c in pool) else 0.0,
    }
    extra = {}
    for name, provider in providers.items():
        if not name or name in weights:
            raise ValueError(f"Invalid or reserved feature name: {name}")
        feature = provider(query, pool)
        if not isfinite(feature.weight):
            raise ValueError(f"Invalid weight for {name}")
        weights[name] = feature.weight
        extra[name] = feature.values

    rows = []
    for rank, (item, retrieval) in enumerate(zip(pool, _normalize(pool, settings.rrf_k), strict=True), 1):
        genre = item if isinstance(item, GenreCandidate) else None
        values = {
            "retrieval": retrieval,
            "genre": genre.match_fraction if genre else 0.0,
            "exclusion": item.exclusion_penalty or 0.0,
        }
        movie_id = item.movie.movie_id
        for name, by_id in extra.items():
            value = by_id.get(movie_id, 0.0)
            values[name] = value if isfinite(value) else 0.0
        score = sum(value * weights[name] for name, value in values.items())
        rows.append(
            CandidateScore(
                movie_id,
                rank,
                values,
                score,
                bm25_rank=item.bm25_rank,
                bm25_score=item.bm25_score,
                e5_rank=item.e5_rank,
                e5_score=item.e5_score,
                rrf_score=item.rrf_score,
                supplemental_genre=genre.supplemental_genre if genre else None,
                matched_genres=sorted(genre.matched_genres) if genre else [],
            )
        )
    rows.sort(key=lambda row: row.final_score, reverse=True)
    if diagnostics is not None:
        diagnostics.ranking = RankingTrace(
            "weighted-v1",
            weights,
            rows,
            [GenreGroup(sorted(group)) for group in groups],
            settings.rrf_k,
            settings.rrf_bm25_weight,
            settings.rrf_e5_weight,
        )
    ordered = [pool[row.input_rank - 1] for row in rows]
    return cover_alternatives(ordered, groups, limit) if weights["genre"] and len(groups) > 1 else ordered
