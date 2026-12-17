"""Recommendation impressions and optional full ranking traces. One writer per file, shared by gRPC workers."""

import json
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from threading import Lock
from uuid import UUID, uuid4

from movie_rag.diagnostics import CandidateScore, Diagnostics
from movie_rag.models import Candidate, RecommendRequest


def _retrieval_score(rank: int, candidate: Candidate) -> CandidateScore:
    score = candidate.rrf_score
    if score is None:
        score = candidate.bm25_score if candidate.bm25_score is not None else candidate.e5_score
    return CandidateScore(
        movie_id=candidate.movie.movie_id,
        input_rank=rank,
        features={} if candidate.exclusion_penalty is None else {"exclusion": candidate.exclusion_penalty},
        final_score=score,
        bm25_rank=candidate.bm25_rank,
        bm25_score=candidate.bm25_score,
        e5_rank=candidate.e5_rank,
        e5_score=candidate.e5_score,
        rrf_score=candidate.rrf_score,
    )


class _RotatingJournal:
    def __init__(self, path: Path, *, max_bytes: int = 32 * 1024 * 1024, backups: int = 5) -> None:
        self._path = path
        self._max_bytes = max_bytes
        self._backups = backups
        self._lock = Lock()

    def _append(self, batch: bytes) -> None:
        with self._lock:
            try:
                size = self._path.stat().st_size
            except FileNotFoundError:
                self._path.parent.mkdir(parents=True, exist_ok=True)
                size = 0
            if size and size + len(batch) > self._max_bytes:
                for i in range(self._backups, 0, -1):
                    source = Path(f"{self._path}.{i - 1}") if i > 1 else self._path
                    if source.exists():
                        source.replace(f"{self._path}.{i}")
            with self._path.open("ab") as stream:
                stream.write(batch)


class ImpressionJournal(_RotatingJournal):
    def record(
        self,
        recommendation_id: str,
        request: RecommendRequest,
        trace: Diagnostics,
        *,
        request_id: str,
        mode: str,
        strategy: str,
        movie_ids: list[int],
    ) -> None:
        if not movie_ids:
            return
        ranking = trace.ranking
        common = {
            "request_id": request_id or None,
            "recommendation_id": str(UUID(recommendation_id) if recommendation_id else uuid4()),
            "timestamp": datetime.now(UTC).isoformat(),
            "algorithm_version": ranking.version if ranking else "retrieval-v1",
            "feature_version": "v1",
            "mode": mode,
            "strategy_used": strategy,
            "requested_strategy": request.strategy,
            "limit": request.limit,
            "candidate_limit": trace.requested_candidate_limit,
            "filters": asdict(request.filters),
            "disable_llm": request.disable_llm,
            "generate_explanations": request.generate_explanations,
            "weights": ranking.weights if ranking else {},
        }
        if ranking:
            common.update(
                rrf_k=ranking.rrf_k,
                bm25_weight=ranking.bm25_weight,
                e5_weight=ranking.e5_weight,
                genre_groups=[group.ids for group in ranking.genre_groups],
            )
            scores = {row.movie_id: row for row in ranking.pool}
        else:
            selected = set(movie_ids)
            scores = {
                c.movie.movie_id: _retrieval_score(rank, c)
                for rank, c in enumerate(trace.candidates, 1)
                if c.movie.movie_id in selected
            }

        # Serialize a whole answer before touching the file, including before rollover.
        lines = []
        for position, movie_id in enumerate(movie_ids, 1):
            row = {**common, "position": position, **asdict(scores[movie_id])}
            lines.append(json.dumps(row, allow_nan=False, separators=(",", ":")) + "\n")
        self._append("".join(lines).encode("utf-8"))


class RankingJournal(_RotatingJournal):
    """One diagnostic row per completed search, including empty and fallback results."""

    def record(
        self,
        recommendation_id: str,
        trace: Diagnostics,
        *,
        request_id: str,
        mode: str,
        strategy: str,
        movie_ids: list[int],
        warnings: list[str],
    ) -> None:
        ranking = trace.ranking
        scores = {row.movie_id: row for row in ranking.pool} if ranking else {}
        candidates = []
        for rank, candidate in enumerate(trace.candidates, 1):
            movie = candidate.movie
            score = scores.get(movie.movie_id) or _retrieval_score(rank, candidate)
            candidates.append({"rank": rank, "title": movie.title, "year": movie.year, **asdict(score)})
        row = {
            "request_id": request_id or None,
            "recommendation_id": str(UUID(recommendation_id)),
            "timestamp": datetime.now(UTC).isoformat(),
            "mode": mode,
            "strategy_used": strategy,
            "algorithm_version": ranking.version if ranking else "retrieval-v1",
            "weights": ranking.weights if ranking else {},
            "candidates": candidates,
            "llm_candidate_ids": trace.llm_candidate_ids,
            "llm_calls": [asdict(call) for call in trace.llm_calls],
            "result_movie_ids": movie_ids,
            "warnings": warnings,
            "timings_ms": trace.timings_ms,
        }
        self._append((json.dumps(row, ensure_ascii=False, allow_nan=False, separators=(",", ":")) + "\n").encode("utf-8"))
