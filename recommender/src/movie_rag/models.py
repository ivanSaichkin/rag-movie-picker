from dataclasses import dataclass, field
from typing import Literal


@dataclass
class Filters:
    genre_ids: list[int] = field(default_factory=list)
    year_from: int | None = None
    year_to: int | None = None
    min_rating: float | None = None


@dataclass
class RecommendRequest:
    query: str
    limit: int | None = None
    filters: Filters = field(default_factory=Filters)
    strategy: str | None = None
    generate_explanations: bool | None = None
    candidate_limit: int | None = None
    disable_llm: bool = False


@dataclass
class Genre:
    id: int
    name: str


@dataclass
class Movie:
    movie_id: int
    title: str
    year: int | None = None
    genres: list[Genre] = field(default_factory=list)
    rating: float | None = None
    vote_count: int = 0
    overview: str = ""


@dataclass
class SearchHit:
    movie: Movie
    score: float


@dataclass
class Recommendation:
    movie: Movie
    reason: str | None = None


@dataclass
class Warning:
    code: str
    message: str


@dataclass
class RecommendResponse:
    mode: str
    strategy_used: str
    items: list[Recommendation] = field(default_factory=list)
    warnings: list[Warning] = field(default_factory=list)
    explanation: str | None = None
    has_matches: bool | None = None


type SearchStrategy = Literal["bm25", "transformer", "hybrid"]


@dataclass
class Candidate:
    """Ranks start at 1. A branch that did not return the movie has no rank or score."""

    movie: Movie
    bm25_rank: int | None = None
    bm25_score: float | None = None
    e5_rank: int | None = None
    e5_score: float | None = None
    rrf_score: float | None = None
    exclusion_penalty: float | None = None
