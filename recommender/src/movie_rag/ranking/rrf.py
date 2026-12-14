import math

from movie_rag.models import Candidate, SearchHit


def collect_candidates(sparse_hits: list[SearchHit], dense_hits: list[SearchHit]) -> list[Candidate]:
    by_id: dict[int, Candidate] = {}
    for rank, hit in enumerate(sparse_hits, start=1):
        by_id.setdefault(hit.movie.movie_id, Candidate(hit.movie, bm25_rank=rank, bm25_score=hit.score))

    for rank, hit in enumerate(dense_hits, start=1):
        candidate = by_id.setdefault(hit.movie.movie_id, Candidate(hit.movie))
        if candidate.e5_rank is None:
            candidate.e5_rank = rank
            candidate.e5_score = hit.score

    return list(by_id.values())


def validate_rrf(k: int, bm25_weight: float, e5_weight: float) -> None:
    if type(k) is not int or k < 1:
        raise ValueError("RRF k must be a positive integer")
    for weight in (bm25_weight, e5_weight):
        if type(weight) not in (int, float) or not math.isfinite(weight) or weight <= 0:
            raise ValueError("RRF weights must be finite and positive")


def fuse_rrf(
    sparse_hits: list[SearchHit],
    dense_hits: list[SearchHit],
    *,
    limit: int,
    k: int = 60,
    bm25_weight: float = 1.0,
    e5_weight: float = 1.0,
) -> list[Candidate]:
    validate_rrf(k, bm25_weight, e5_weight)
    if limit < 1:
        raise ValueError("RRF limit must be positive")
    candidates = collect_candidates(sparse_hits, dense_hits)
    for candidate in candidates:
        bm25 = bm25_weight / (k + candidate.bm25_rank) if candidate.bm25_rank is not None else 0.0
        e5 = e5_weight / (k + candidate.e5_rank) if candidate.e5_rank is not None else 0.0
        candidate.rrf_score = bm25 + e5
    candidates.sort(key=lambda c: (-(c.rrf_score or 0.0), c.movie.movie_id))
    return candidates[:limit]
