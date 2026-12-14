"""Exact catalog lookup for movie examples."""

import csv
import hashlib
import re
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date
from io import TextIOWrapper
from pathlib import Path
from typing import Protocol

from movie_rag.genres import parse_genres

_PREFIX = re.compile(
    r"^(?:(?:фильмы?|кино|что[- ]то)\s+)?(?:похож(?:ее|ие|ий|е)\s+на|как|вроде|по типу|наподобие|в духе)"
    r"(?:\s+фильма?)?[\s:]+",
    re.IGNORECASE,
)
_YEAR = re.compile(r"(?:\s+|,\s*|\s*\()((?:18|19|20)\d{2})(?:\s*г(?:ода|\.)?)?\)?$", re.IGNORECASE)
_PAIRS = {"«": "»", '"': '"', "“": "”", "„": "“", "(": ")", "'": "'"}


_COMPARISON = r"(?:похож\w* на|как|вроде|по типу|наподобие|на подобии|в духе)(?:\s+фильм(?:а|ов)?)?"
_CONTEXT = re.compile(
    rf"\b(?:(?P<negative>не(?:\s+(?:хочу|люблю|предлагай(?:те)?|надо))?|без|кроме|исключи(?:ть|те|в)?|исключая)"
    rf"(?:\s+{_COMPARISON})?|{_COMPARISON})[\s:]+",
    re.I,
)
_QUOTED = re.compile(r'(?:«[^»]+»|"[^"]+"|“[^”]+”|„[^“]+“)(?:\s*\(?(?:18|19|20)\d{2}\)?(?:\s*года)?)?')
_POSTFIX = re.compile(r"\s+не\s+(?:предлагать|предлагай(?:те)?|хочу|надо|люблю)$", re.I)
# Keep list separators inside quoted titles and commas introducing release years.
_SEPARATOR = re.compile(
    r'(?P<quoted>«[^»]+»|"[^"]+"|“[^”]+”|„[^“]+“|\([^()]+\))'
    r"|[.!?](?=\s|$)|\b(?:но|а|зато)\b"
    r"|(?<=\S)\s+(?=(?:без|кроме|не как|исключая)\s)"
    r"|,(?!\s*(?:18|19|20)\d{2}\b)|[;/+\n]|\b(?:и|или)\b",
    re.I,
)


def _items(query: str) -> Iterator[tuple[str, str]]:
    start = 0
    connector = ""
    for separator in _SEPARATOR.finditer(query):
        if separator["quoted"] or (separator.start() == start and separator[0].isspace() and separator[0] != "\n"):
            continue
        yield connector, query[start : separator.start()].strip()
        connector = separator[0].strip()
        start = separator.end()
    yield connector, query[start:].strip()


class TitleResolver(Protocol):
    def extract(self, query: str) -> "MovieExamples": ...


@dataclass(frozen=True, slots=True)
class MovieExamples:
    text: str
    positive: tuple[int, ...] = ()
    excluded: frozenset[int] = frozenset()


@dataclass(frozen=True, slots=True)
class MovieRef:
    movie_id: int
    year: int | None


def _key(text: str) -> str:
    return " ".join(text.casefold().replace("ё", "е").split())


def _ambiguous_word(title: str) -> bool:
    if len(title) <= 3 or _key(title) in {"фильм", "фильмы", "сериал", "сериалы", "кино"}:
        return True
    return " " not in title and bool(parse_genres(title))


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
        if year is None and title == text and _ambiguous_word(title):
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

    def extract(self, query: str) -> MovieExamples:
        """Resolve complete list items only. An explicit veto wins over a repeated positive ID."""
        if (single := self.resolve(query)) is not None:
            return MovieExamples("", (single,), frozenset({single}))

        positive: dict[int, None] = {}
        negative: set[int] = set()
        parts = []
        veto = False
        previous_text = False
        for connector, raw in _items(query):
            if connector.lower() in {"а", "но", "зато", ".", "!", "?"}:
                veto = False
            if not raw:
                continue
            item = raw
            prefix = ""
            quoted = _QUOTED.search(raw)
            marker = _CONTEXT.search(raw, 0, quoted.start() if quoted else len(raw))
            suffix = _POSTFIX.search(raw)
            if marker and not self.lookup(raw) and not suffix:
                prefix = raw[: marker.start()].strip()
                veto = bool(marker["negative"])
                item = raw[marker.end() :].strip()
            if suffix:
                veto = True
                item = item[: suffix.start()].strip()

            movie_id = self.resolve(item)
            # A quoted title can occur in the middle of a longer wish.
            if movie_id is None and (quoted := _QUOTED.search(item)):
                movie_id = self.resolve(quoted[0])
                prefix = " ".join(f"{prefix} {item[: quoted.start()]} {item[quoted.end() :]}".split())
            remaining = raw if movie_id is None else prefix
            if remaining:
                if previous_text and connector:
                    parts.append(connector)
                parts.append(remaining)
            previous_text = bool(remaining)
            if movie_id is None:
                continue
            if veto:
                negative.add(movie_id)
            else:
                positive[movie_id] = None

        excluded = frozenset(positive.keys() | negative)
        if not excluded:
            return MovieExamples(query)
        text = re.sub(r"\s+([,.!?;])", r"\1", " ".join(parts))
        return MovieExamples(text, tuple(key for key in positive if key not in negative), excluded)
