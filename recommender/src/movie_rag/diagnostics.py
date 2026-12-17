from dataclasses import dataclass, field

from movie_rag.models import Candidate


@dataclass
class LLMAttempt:
    attempt: int = 1
    elapsed_ms: float = 0
    http_status: int | None = None
    provider_response: str = ""
    content: str = ""
    error: str = ""
    truncated: bool = False


@dataclass
class LLMCallTrace:
    stage: str = "ranking"
    request_json: str = ""
    elapsed_ms: float = 0
    validation_error: str = ""
    attempts: list[LLMAttempt] = field(default_factory=list)
    request_truncated: bool = False


@dataclass
class CandidateScore:
    movie_id: int
    input_rank: int
    features: dict[str, float]
    final_score: float
    bm25_rank: int | None
    bm25_score: float | None
    e5_rank: int | None
    e5_score: float | None
    rrf_score: float | None
    supplemental_genre: int | None = None
    matched_genres: list[int] = field(default_factory=list)


@dataclass
class GenreGroup:
    ids: list[int]


@dataclass
class RankingTrace:
    version: str
    weights: dict[str, float]
    pool: list[CandidateScore]
    genre_groups: list[GenreGroup]
    rrf_k: int
    bm25_weight: float
    e5_weight: float


@dataclass
class Diagnostics:
    requested_candidate_limit: int = 0
    candidates: list[Candidate] = field(default_factory=list)
    llm_candidate_ids: list[int] = field(default_factory=list)
    llm_calls: list[LLMCallTrace] = field(default_factory=list)
    timings_ms: dict[str, float] = field(default_factory=dict)
    ranking: RankingTrace | None = None
