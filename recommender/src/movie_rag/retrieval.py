from dataclasses import dataclass, field

from movie_rag.adapters.storage import SearchStore
from movie_rag.encoders.base import DenseVector, SparseVector, TextEncoder
from movie_rag.models import Candidate, Filters, SearchHit, SearchStrategy, Warning
from movie_rag.ranking.rrf import collect_candidates, fuse_rrf, validate_rrf


@dataclass
class RetrievalResult:
    candidates: list[Candidate]
    strategy_used: SearchStrategy
    warnings: list[Warning] = field(default_factory=list)


class RetrievalPipeline:
    def __init__(
        self,
        sparse_encoder: TextEncoder[SparseVector] | None,
        dense_encoder: TextEncoder[DenseVector] | None,
        store: SearchStore,
        *,
        rrf_k: int = 60,
        bm25_weight: float = 1.0,
        e5_weight: float = 1.0,
    ) -> None:
        validate_rrf(rrf_k, bm25_weight, e5_weight)
        self._bm25_weight = bm25_weight
        self._e5_weight = e5_weight
        self._sparse_encoder = sparse_encoder
        self._dense_encoder = dense_encoder
        self._store = store
        self._rrf_k = rrf_k

    def search(
        self,
        query: str,
        *,
        filters: Filters,
        candidate_limit: int,
        strategy: SearchStrategy,
    ) -> RetrievalResult:
        """Return up to candidate_limit movies that match the filters, ordered by relevance.

        The limit must be positive. Each movie_id appears at most once.
        """
        if candidate_limit < 1:
            raise ValueError("candidate_limit must be positive")
        if strategy not in ("bm25", "transformer", "hybrid"):
            raise ValueError(f"Unknown search strategy: {strategy}")

        branches = ("bm25", "transformer") if strategy == "hybrid" else (strategy,)
        sparse_hits: list[SearchHit] | None = None
        dense_hits: list[SearchHit] | None = None
        failures: dict[str, OSError | RuntimeError] = {}
        if "bm25" in branches:
            try:
                sparse_hits = self._search_bm25(query, filters, candidate_limit)
            except (OSError, RuntimeError) as exc:
                failures["bm25"] = exc
        if "transformer" in branches:
            try:
                dense_hits = self._search_e5(query, filters, candidate_limit)
            except (OSError, RuntimeError) as exc:
                failures["transformer"] = exc

        if strategy in failures:
            raise failures[strategy]
        if len(failures) == 2:
            raise RuntimeError("Both retrieval branches failed") from failures["transformer"]

        if sparse_hits is not None and dense_hits is not None:
            candidates = fuse_rrf(
                sparse_hits,
                dense_hits,
                limit=candidate_limit,
                k=self._rrf_k,
                bm25_weight=self._bm25_weight,
                e5_weight=self._e5_weight,
            )
            return RetrievalResult(candidates, "hybrid")

        candidates = collect_candidates(sparse_hits or [], dense_hits or [])
        used: SearchStrategy = "bm25" if sparse_hits is not None else "transformer"
        warnings = [Warning(code="RETRIEVAL_DEGRADED", message=f"Ветка {branch} недоступна.") for branch in failures]
        return RetrievalResult(candidates[:candidate_limit], used, warnings)

    def _search_bm25(self, query: str, filters: Filters, limit: int) -> list[SearchHit]:
        if self._sparse_encoder is None:
            raise ValueError("BM25 encoder is required for this strategy")
        vector = self._sparse_encoder.encode_query(query)
        return self._store.search_sparse(vector, filters=filters, limit=limit)

    def _search_e5(self, query: str, filters: Filters, limit: int) -> list[SearchHit]:
        if self._dense_encoder is None:
            raise ValueError("E5 encoder is required for this strategy")
        vector = self._dense_encoder.encode_query(query)
        return self._store.search_dense(vector, filters=filters, limit=limit)
