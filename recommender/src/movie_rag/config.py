import tomllib
from pathlib import Path
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, PositiveFloat, PositiveInt, field_validator, model_validator

from movie_rag.encoders.e5 import E5Encoder
from movie_rag.models import SearchStrategy


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid")


Weight = Annotated[float, Field(strict=True, ge=0, allow_inf_nan=False)]


class SearchSettings(Settings, frozen=True):
    query_preparer: bool = Field(default=False, strict=True)
    genre_preferences: bool = Field(default=False, strict=True)
    exclusions: bool = Field(default=False, strict=True)
    movie_titles: bool = Field(default=False, strict=True)
    rerank: bool = Field(default=False, strict=True)
    retrieval_weight: Weight = 1.0
    genre_weight: Weight = 0.35
    exclusion_weight: Weight = 0.2
    mood_weight: Weight = 0.0
    mood_standardize: bool = Field(default=True, strict=True)
    quality_weight: Weight = 0.0
    quality_prior_votes: PositiveInt = Field(default=100, strict=True)
    popularity_weight: Weight = 0.0
    default_strategy: SearchStrategy = "hybrid"
    default_results: PositiveInt = 10
    max_results: PositiveInt = 50
    candidate_multiplier: PositiveInt = 3
    min_candidates: PositiveInt = 30
    max_candidates: PositiveInt = 1000
    generate_explanations: bool = True
    rrf_k: PositiveInt = Field(default=60, strict=True)
    rrf_bm25_weight: float = Field(default=1.0, strict=True, gt=0, allow_inf_nan=False)
    rrf_e5_weight: float = Field(default=1.0, strict=True, gt=0, allow_inf_nan=False)

    @model_validator(mode="after")
    def validate_limits(self) -> Self:
        if not self.default_results <= self.max_results <= self.max_candidates:
            raise ValueError("Expected default_results <= max_results <= max_candidates")
        if self.min_candidates > self.max_candidates:
            raise ValueError("min_candidates exceeds max_candidates")
        return self


class IndexSettings(Settings):
    state_dir: Path = Path("data/index_bm25")
    dataset_path: Path = Path("movies.csv")
    batch_size: PositiveInt = 128
    enabled_vectors: set[Literal["bm25", "transformer"]]

    @field_validator("enabled_vectors", mode="before")
    @classmethod
    def validate_vectors(cls, vectors: list[str]) -> list[str]:
        if not isinstance(vectors, (list, set, tuple)) or not vectors or len(set(vectors)) != len(vectors):
            raise ValueError("Expected distinct index vectors")
        return vectors


class BM25Settings(Settings):
    k1: PositiveFloat = 1.5
    b: float = Field(default=0.75, ge=0, le=1)
    tokenizer: Literal["snowball-ru-en-v1"] = "snowball-ru-en-v1"


class QdrantSettings(Settings):
    collection: str = Field(default="movies", min_length=1)
    url: str | None = None
    path: Path | None = None


class TransformerSettings(Settings):
    device: str = "cpu"
    batch_size: PositiveInt = 16
    local_only: bool = False


class ServerSettings(Settings):
    address: str = "127.0.0.1:50051"
    workers: PositiveInt = 4
    request_timeout_seconds: PositiveFloat = 60


class LLMSettings(Settings):
    enabled: bool = False
    base_url: str = "https://openrouter.ai/api/v1"
    model: str = ""
    reasoning_enabled: bool | None = None
    structured_outputs: bool = True
    titles_only: bool = Field(default=False, strict=True)
    api_key_env: str = "LLM_API_KEY"
    timeout_seconds: PositiveFloat = 20
    max_output_tokens: PositiveInt = 4096
    context_bytes: PositiveInt = 24000


class ServiceSettings(Settings):
    llm: LLMSettings = LLMSettings()
    index: IndexSettings
    qdrant: QdrantSettings = QdrantSettings(url="http://127.0.0.1:6333")
    bm25: BM25Settings = BM25Settings()
    search: SearchSettings = SearchSettings()
    transformer: TransformerSettings = TransformerSettings()
    server: ServerSettings = ServerSettings()

    @property
    def available_strategies(self) -> list[str]:
        vectors = sorted(self.index.enabled_vectors)
        return vectors + ["hybrid"] if len(vectors) == 2 else vectors

    @model_validator(mode="after")
    def validate_service(self) -> Self:
        if self.search.default_strategy not in self.available_strategies:
            raise ValueError("Default strategy unavailable for this index")
        if self.qdrant.url and self.qdrant.path:
            raise ValueError("Choose either Qdrant URL or path")
        return self

    def index_config(self) -> dict:
        vectors = self.index.enabled_vectors
        config = {"collection": self.qdrant.collection, "vectors": sorted(vectors), "format": "movie-text-v2"}
        if "bm25" in vectors:
            config["bm25"] = self.bm25.model_dump()
        if "transformer" in vectors:
            config["transformer"] = {"model": E5Encoder.MODEL_ID, "revision": E5Encoder.REVISION, "normalize": True}
        return config


def load_config(path: Path) -> ServiceSettings:
    with path.open("rb") as stream:
        settings = ServiceSettings.model_validate(tomllib.load(stream))
    base = path.resolve().parent
    settings.index.state_dir = base / settings.index.state_dir
    settings.index.dataset_path = base / settings.index.dataset_path
    if settings.qdrant.path is not None:
        settings.qdrant.path = base / settings.qdrant.path
    return settings
