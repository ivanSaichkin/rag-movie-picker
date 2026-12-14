"""Exact catalog lookup for a single positive movie example."""

import csv
import hashlib
import re
from dataclasses import dataclass
from datetime import date
from io import TextIOWrapper
from pathlib import Path
from typing import Protocol

_PREFIX = re.compile(
    r"^(?:(?:фильмы?|кино|что[- ]то)\s+)?(?:похож(?:ее|ие|ий|е)\s+на|как|вроде|по типу|наподобие|в духе)"
    r"(?:\s+фильма?)?[\s:]+",
    re.IGNORECASE,
)
_YEAR = re.compile(r"(?:\s+|,\s*|\s*\()((?:18|19|20)\d{2})(?:\s*г(?:ода|\.)?)?\)?$", re.IGNORECASE)
_PAIRS = {"«": "»", '"': '"', "“": "”", "„": "“", "(": ")", "'": "'"}


class TitleResolver(Protocol):
    def resolve(self, query: str) -> int | None: ...


@dataclass(frozen=True, slots=True)
class MovieRef:
    movie_id: int
    year: int | None


def _key(text: str) -> str:
    return " ".join(text.casefold().replace("ё", "е").split())


def _unwrap(text: str) -> str:
    if len(text) >= 2 and _PAIRS.get(text[0]) == text[-1]:
        return text[1:-1].strip()
    return text


class MovieTitles:
    def __init__(self) -> None:
        self._titles: dict[str, tuple[MovieRef, ...]] = {}

    @classmethod
    def from_csv(cls, path: Path, *, dataset_sha256: str) -> "MovieTitles":
        """Use dataset_sha256 from the ready manifest verified against the collection."""
        titles = cls()
        with path.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != dataset_sha256:
                raise ValueError("Movie title dataset does not match the index manifest")
            stream.seek(0)

            with TextIOWrapper(stream, encoding="utf-8-sig", newline="") as source:
                for row in csv.DictReader(source):
                    release = row.get("release_date")
                    ref = MovieRef(int(row["id"]), date.fromisoformat(release).year if release else None)
                    for name in {_key(row["title"]), _key(row.get("original_title") or "")}:
                        if name:
                            titles._titles[name] = (*titles._titles.get(name, ()), ref)
        return titles

    def lookup(self, title: str, year: int | None = None) -> tuple[MovieRef, ...]:
        matches = self._titles.get(_key(title), ())
        return matches if year is None else tuple(movie for movie in matches if movie.year == year)

    def resolve(self, query: str) -> int | None:
        text = query.strip()
        if not self.lookup(_unwrap(text)):
            text = text.rstrip(".!?").strip()
        if re.match(r"^(?:не|без|кроме|исключи)\b", text, re.IGNORECASE):
            return None
        title, year = self._split_year(text)
        # Prefer a complete title such as "Как приручить дракона" over a comparison.
        if not self.lookup(title) and (prefix := _PREFIX.match(title)):
            title, year = self._split_year(text[prefix.end() :].strip())
        if year is None and title == text and len(title) <= 3:
            return None
        matches = self.lookup(title, year)
        return matches[0].movie_id if len(matches) == 1 else None

    def _split_year(self, text: str) -> tuple[str, int | None]:
        title = _unwrap(text)
        year = None
        # A number can be part of a title, e.g. "Blade Runner 2049".
        if not self.lookup(title) and (match := _YEAR.search(title)):
            year = int(match[1])
            title = _unwrap(title[: match.start()].strip())
        return title, year
