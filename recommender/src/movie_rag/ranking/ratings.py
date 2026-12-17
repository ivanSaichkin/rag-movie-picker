"""Independent reliability and audience-size signals for weighted ranking."""

import csv
import hashlib
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from math import log1p
from pathlib import Path

from movie_rag.config import SearchSettings
from movie_rag.models import Candidate, Movie
from movie_rag.ranking.weighted import Feature, FeatureProvider


@dataclass(frozen=True)
class CatalogStats:
    mean: float
    max_votes: int

    @classmethod
    def from_csv(cls, path: Path, dataset_sha256: str) -> "CatalogStats":
        with path.open("rb") as source:
            if hashlib.file_digest(source, "sha256").hexdigest() != dataset_sha256:
                raise ValueError("Rating dataset does not match the index")
        total = 0.0
        count = maximum = 0
        with path.open(encoding="utf-8-sig", newline="") as stream:
            for row in csv.DictReader(stream):
                votes = int(row.get("vote_count") or 0)
                maximum = max(maximum, votes)
                if votes > 0 and row.get("vote_average"):
                    rating = float(row["vote_average"])
                    if 0 <= rating <= 10:
                        total += rating
                        count += 1
        # Without rated titles the prior must be identical for every candidate.
        return cls(total / count if count else 5.0, maximum)


@dataclass(frozen=True)
class Quality:
    weight: float
    mean: float
    prior_votes: int

    def score(self, movie: Movie) -> float:
        if movie.vote_count <= 0 or movie.rating is None or not 0 <= movie.rating <= 10:
            return self.mean / 10
        trust = movie.vote_count / (movie.vote_count + self.prior_votes)
        return (self.mean + trust * (movie.rating - self.mean)) / 10

    def __call__(self, query: str, pool: Sequence[Candidate]) -> Feature:
        return Feature(self.weight, {c.movie.movie_id: self.score(c.movie) for c in pool})


_HIT = re.compile(r"\b(?:хит(?:ы|ов|а|ом)?|блокбастер\w*|популярн\w*|кассов\w*|нашумевш\w*)\b")
_RARE = re.compile(
    r"\b(?:мало[\s-]?известн\w*|непопулярн\w*|неизвестн\w*\s+(?:кино|фильм\w*)|не на слуху|мало кто (?:видел|знает))\b"
)
_TOPIC = re.compile(r"\b(?:про|о|об|где|в котором|на тему|в духе|похож\w*)\s+\w")


@dataclass(frozen=True)
class Popularity:
    weight: float
    max_votes: int

    def __call__(self, query: str, pool: Sequence[Candidate]) -> Feature:
        text = query.casefold()
        if _RARE.search(text) or re.search(r"\b(?:не|без)\s+" + _HIT.pattern, text):
            direction = -1
        elif _HIT.search(text):
            direction = 1
        else:
            direction = 0
        weight = self.weight * direction * (0.25 if _TOPIC.search(text) else 1.0)
        scale = log1p(self.max_votes)
        return Feature(
            weight,
            {c.movie.movie_id: log1p(min(max(c.movie.vote_count, 0), self.max_votes)) / scale if scale else 0.0 for c in pool},
        )


def _diagnostic(value: Callable[[Movie], float]) -> FeatureProvider:
    # Keep inputs for the full pool even if the candidate list is later truncated.
    def provide(query: str, pool: Sequence[Candidate]) -> Feature:
        return Feature(0.0, {c.movie.movie_id: value(c.movie) for c in pool})

    return provide


def rating_features(settings: SearchSettings, path: Path, dataset_sha256: str) -> dict[str, FeatureProvider]:
    stats = CatalogStats.from_csv(path, dataset_sha256)
    providers = {"vote_count": _diagnostic(lambda movie: movie.vote_count)}
    if settings.quality_weight:
        providers["quality"] = Quality(settings.quality_weight, stats.mean, settings.quality_prior_votes)
        providers["rating"] = _diagnostic(lambda movie: movie.rating if movie.rating is not None else -1.0)
        providers["catalog_mean"] = _diagnostic(lambda movie: stats.mean)
        providers["prior_votes"] = _diagnostic(lambda movie: settings.quality_prior_votes)
    if settings.popularity_weight:
        providers["popularity"] = Popularity(settings.popularity_weight, stats.max_votes)
        providers["max_votes"] = _diagnostic(lambda movie: stats.max_votes)
    return providers
