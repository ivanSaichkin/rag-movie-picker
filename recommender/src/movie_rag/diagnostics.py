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
class Diagnostics:
    requested_candidate_limit: int = 0
    candidates: list[Candidate] = field(default_factory=list)
    llm_candidate_ids: list[int] = field(default_factory=list)
    llm_calls: list[LLMCallTrace] = field(default_factory=list)
    timings_ms: dict[str, float] = field(default_factory=dict)
