import tomllib
from pathlib import Path
from typing import Literal, Self

from pydantic import BaseModel, PositiveFloat, PositiveInt, model_validator

from movie_rag.models import SearchStrategy


class SearchSettings(BaseModel, frozen=True):
    default_strategy: SearchStrategy = "hybrid"
    default_results: PositiveInt = 10
    max_results: PositiveInt = 50
    candidate_multiplier: PositiveInt = 3
    min_candidates: PositiveInt = 30
    max_candidates: PositiveInt = 1000
    generate_explanations: bool = True
    rrf_k: PositiveInt = 60

    @model_validator(mode="after")
    def validate_limits(self) -> Self:
        if not self.default_results <= self.max_results <= self.max_candidates:
            raise ValueError("Expected default_results <= max_results <= max_candidates")
        if self.min_candidates > self.max_candidates:
            raise ValueError("min_candidates exceeds max_candidates")
        return self


class IndexSettings(BaseModel):
    state_dir: Path
    enabled_vectors: set[Literal["bm25", "transformer"]]


class QdrantSettings(BaseModel):
    collection: str
    url: str | None = None
    path: Path | None = None


class TransformerSettings(BaseModel):
    device: str = "cpu"
    batch_size: PositiveInt = 16
    local_only: bool = False


class ServerSettings(BaseModel):
    address: str = "127.0.0.1:50051"
    workers: PositiveInt = 4
    request_timeout_seconds: PositiveFloat = 60


class LLMSettings(BaseModel):
    enabled: bool = False
    base_url: str = "https://openrouter.ai/api/v1"
    model: str = ""
    reasoning_enabled: bool | None = None
    structured_outputs: bool = True
    api_key_env: str = "LLM_API_KEY"
    timeout_seconds: PositiveFloat = 20
    max_output_tokens: PositiveInt = 4096
    context_bytes: PositiveInt = 24000


class ServiceSettings(BaseModel):
    llm: LLMSettings = LLMSettings()
    index: IndexSettings
    qdrant: QdrantSettings
    search: SearchSettings
    transformer: TransformerSettings = TransformerSettings()
    server: ServerSettings = ServerSettings()


def load_config(path: Path) -> ServiceSettings:
    with path.open("rb") as stream:
        return ServiceSettings.model_validate(tomllib.load(stream))
