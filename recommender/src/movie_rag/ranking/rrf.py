from movie_rag.models import Candidate, SearchHit


def collect_candidates(sparse_hits: list[SearchHit], dense_hits: list[SearchHit]) -> list[Candidate]:
    by_id: dict[int, Candidate] = {}
    for rank, hit in enumerate(sparse_hits, start=1):
        by_id[hit.movie.movie_id] = Candidate(hit.movie, bm25_rank=rank, bm25_score=hit.score)

    for rank, hit in enumerate(dense_hits, start=1):
        candidate = by_id.setdefault(hit.movie.movie_id, Candidate(hit.movie))
        candidate.e5_rank = rank
        candidate.e5_score = hit.score

    return list(by_id.values())


def fuse_rrf(sparse_hits: list[SearchHit], dense_hits: list[SearchHit], *, limit: int, k: int = 60) -> list[Candidate]:
    if k < 1 or limit < 1:
        raise ValueError("RRF k and limit must be positive")
    candidates = collect_candidates(sparse_hits, dense_hits)
    for candidate in candidates:
        ranks = (candidate.bm25_rank, candidate.e5_rank)
        candidate.rrf_score = sum(1 / (k + rank) for rank in ranks if rank is not None)
    candidates.sort(key=lambda c: (-(c.rrf_score or 0.0), c.movie.movie_id))
    return candidates[:limit]
