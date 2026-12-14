"""Offline E5 projections and request-scoped mood similarity."""

import hashlib
import math
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from movie_rag.encoders.base import DenseVector, TextEncoder
from movie_rag.encoders.e5 import E5Encoder
from movie_rag.models import Candidate
from movie_rag.ranking.mood_categories import CATEGORIES, mood_intent
from movie_rag.ranking.weighted import Feature

DESCRIPTIONS = [description for _, description, _ in CATEGORIES]
DESCRIPTION_HASH = hashlib.sha256("\n".join(DESCRIPTIONS).encode()).hexdigest()
NORMALIZATION = "cosine-f32-centered-zscore-v1"
EPSILON = 1e-6


@dataclass(frozen=True)
class MoodIndex:
    index_id: str
    count: int

    @classmethod
    def from_manifest(cls, manifest: dict) -> "MoodIndex":
        expected = {"model": E5Encoder.MODEL_ID, "revision": E5Encoder.REVISION, "normalize": True}
        if manifest["config"].get("transformer") != expected or manifest["vector_schema"]["dimension"] != E5Encoder.DIMENSION:
            raise ValueError("Mood requires the indexed normalized E5 model")
        return cls(manifest["index_id"], manifest["catalog"]["movie_count"])

    def metadata(self) -> dict[str, str]:
        return dict(
            index_id=self.index_id,
            descriptions=DESCRIPTION_HASH,
            normalization=NORMALIZATION,
            model=E5Encoder.MODEL_ID,
            revision=E5Encoder.REVISION,
        )


def validate_vectors(vectors: np.ndarray, count: int) -> None:
    if (
        not np.issubdtype(vectors.dtype, np.floating)
        or vectors.shape != (count, E5Encoder.DIMENSION)
        or not np.allclose(np.linalg.norm(vectors, axis=1), 1, atol=1e-4)
    ):
        raise ValueError("Expected normalized E5 vectors")


def _unit_profiles(values: np.ndarray) -> np.ndarray:
    # Remove common E5 affinity across categories before comparing the shape.
    centered = values - values.mean(axis=-1, keepdims=True)
    norms = np.linalg.norm(centered, axis=-1, keepdims=True)
    return np.divide(centered, norms, out=np.zeros_like(centered), where=norms > EPSILON)


class MoodProvider:
    def __init__(
        self, path: Path, index: MoodIndex, encoder: TextEncoder[DenseVector], *, weight: float = 0.2, standardize: bool = True
    ) -> None:
        if not math.isfinite(weight) or weight < 0:
            raise ValueError("Invalid mood weight")
        self.weight = weight
        self.encoder = encoder
        with np.load(path, allow_pickle=False) as data:
            for key, expected in index.metadata().items():
                if key not in data or data[key].item() != expected:
                    raise ValueError(f"Incompatible mood {key}")
            if not {"ids", "axes", "profiles"}.issubset(data.files):
                raise ValueError("Incomplete mood index")
            self.ids, self.axes, profiles = data["ids"], data["axes"], data["profiles"]
        if (
            self.ids.shape != (index.count,)
            or self.ids.dtype != np.int64
            or index.count < 1
            or self.ids[0] <= 0
            or np.any(self.ids[1:] <= self.ids[:-1])
        ):
            raise ValueError("Invalid mood movie IDs")
        validate_vectors(self.axes, len(CATEGORIES))
        if (
            profiles.shape != (index.count, len(CATEGORIES))
            or profiles.dtype != np.float32
            or not np.all(np.abs(profiles) <= 1 + EPSILON)
        ):
            raise ValueError("Invalid mood profiles")
        self.mean = profiles.mean(axis=0, dtype=np.float64) if standardize else np.zeros(len(CATEGORIES))
        std = profiles.std(axis=0, dtype=np.float64) if standardize else np.ones(len(CATEGORIES))
        self.scale = np.where(std > EPSILON, std, np.inf)
        profiles -= self.mean
        profiles /= self.scale
        self.profiles = _unit_profiles(profiles)

    def __call__(self, query: str, pool: Sequence[Candidate]) -> Feature:
        if not self.weight or not pool:
            return Feature(0, {})
        intent, confidence = mood_intent(query)
        if not confidence:
            return Feature(0, {})
        vector = np.asarray(self.encoder.encode_query(intent), dtype=np.float64)
        if vector.shape != (self.axes.shape[1],) or not np.isfinite(vector).all():
            return Feature(0, {})
        norm = np.linalg.norm(vector)
        if not np.isfinite(norm) or norm <= EPSILON:
            return Feature(0, {})
        raw = self.axes @ (vector / norm)
        if np.ptp(raw) <= EPSILON:
            return Feature(0, {})
        profile = _unit_profiles((raw - self.mean) / self.scale)
        if not profile.any():
            return Feature(0, {})
        ids = [item.movie.movie_id for item in pool]
        positions = np.searchsorted(self.ids, ids)
        if np.any(positions >= len(self.ids)) or not np.array_equal(self.ids[positions], ids):
            raise ValueError("Movie missing from mood index")
        scores = self.profiles[positions] @ profile
        return Feature(self.weight * confidence, dict(zip(ids, scores.clip(-1, 1).tolist(), strict=True)))
