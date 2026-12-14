"""Measure synchronous JSONL overhead without search, networking, or model calls."""

from pathlib import Path
from statistics import median, quantiles
from tempfile import TemporaryDirectory
from time import perf_counter_ns
from uuid import uuid4

from movie_rag.adapters.impressions import ImpressionJournal
from movie_rag.diagnostics import CandidateScore, Diagnostics, RankingTrace
from movie_rag.models import RecommendRequest


def main() -> None:
    weights = {"retrieval": 1.0, "genre": 0.35, "exclusion": -0.2, "quality": 0.1, "popularity": 0.1}
    pool = [
        CandidateScore(i, i, dict.fromkeys(weights, 0.5), sum(weights.values()) / 2, i, 3.0, i, 0.8, 2 / (60 + i))
        for i in range(1, 101)
    ]
    trace = Diagnostics(requested_candidate_limit=len(pool), ranking=RankingTrace("weighted-v1", weights, pool, [], 60, 1, 1))
    request = RecommendRequest("synthetic", limit=5, disable_llm=True)
    with TemporaryDirectory() as directory:
        path = Path(directory) / "impressions.jsonl"
        journal = ImpressionJournal(path)
        samples = []
        for i in range(1100):
            key = str(uuid4())
            start = perf_counter_ns()
            journal.record(key, request, trace, mode="retrieval_only", strategy="hybrid", movie_ids=[5, 3, 1, 4, 2])
            if i >= 100:
                samples.append((perf_counter_ns() - start) / 1e6)
        print(f"n={len(samples)} median={median(samples):.3f} ms p95={quantiles(samples, n=100)[94]:.3f} ms")
        print(f"{path.stat().st_size / 1100:.0f} bytes/answer")


if __name__ == "__main__":
    main()
