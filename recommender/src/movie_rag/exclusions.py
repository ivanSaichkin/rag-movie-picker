"""Separate Russian exclusions from retrieval text and evaluate them on catalog cards."""

import re
from dataclasses import dataclass, replace
from typing import Protocol

from movie_rag.models import Filters, Movie, SearchStrategy, Warning
from movie_rag.retrieval import RetrievalResult


class SearchPipeline(Protocol):
    def search(self, query: str, *, filters: Filters, candidate_limit: int, strategy: SearchStrategy) -> RetrievalResult: ...


@dataclass(frozen=True)
class Restriction:
    pattern: str
    genre_id: int | None = None
    topic: bool = False
    scene_only: bool = False


# TMDB Music also covers films about musicians. It cannot establish that a film is a musical.
_RULES = (
    Restriction(r"приключени\w*|adventure", 12),
    Restriction(r"криминал\w*|crime", 80),
    Restriction(r"ужастик\w*|ужас(?:ы|ов|ами|а)?|хоррор\w*|horror", 27),
    Restriction(r"комеди(?:я|ю|и|й|ями)|comedy", 35),
    Restriction(r"триллер\w*|thriller", 53),
    Restriction(r"драм(?:а|у|ы|ами)?|drama", 18),
    Restriction(r"боевик\w*|экшен\w*|action", 28),
    Restriction(r"фантастик\w*|science fiction", 878),
    Restriction(r"фэнтези|fantasy", 14),
    Restriction(r"мультфильм\w*|мультик\w*|анимаци\w*|animation", 16),
    Restriction(r"детектив\w*|mystery", 9648),
    Restriction(r"мелодрам\w*|романтик\w*|romance", 10749),
    Restriction(r"вестерн\w*|western", 37),
    Restriction(r"документалк\w*|documentary", 99),
    Restriction(r"войн(?:а|у|ы|е|ой)?|военн\w* фильм\w*|war", 10752, topic=True),
    Restriction(r"сл[эе]шер\w*|slasher"),
    Restriction(r"мюзикл\w*|musical"),
    Restriction(r"супергеро\w*"),
    Restriction(r"ремейк\w*"),
    Restriction(r"скример\w*"),
    Restriction(r"расчлен[её]нк\w*|расчленени\w*"),
    Restriction(r"кровь|крови|кровью|кровопролити\w*"),
    Restriction(r"насили[еяю]|насилием"),
    Restriction(r"пыт(?:ки|ок|ками|ку|ка)"),
    Restriction(r"убийств\w*"),
    Restriction(r"жестокост\w*"),
    Restriction(r"пошлост\w*"),
    Restriction(r"(?:туалетн\w*|генитальн\w*) юмор\w*"),
    Restriction(r"секс(?:а|ом)?|сексуальн\w* сцен\w*|постельн\w* сцен\w*|эротик\w*"),
)
_TERM = re.compile(r"\b(?:" + "|".join(f"({rule.pattern})" for rule in _RULES) + r")\b", re.I)
_QUOTES = re.compile(r'«[^»]*»|"[^"]*"|“[^”]*”|„[^“]*“')
_MARKER = re.compile(
    r"\b(?:(?:но|а|только|желательно)\s+)?"
    r"(?:(?:без|кроме|исключая|исключить|никаких|не\s+(?:хочу|люблю|надо|нужно|предлагайте|должно быть)"
    r"|чтобы не было|где нет|в котором нет)"
    r"|не(?=\s+(?!только\b)))\s+",
    re.I,
)
_BOUNDARY = re.compile(
    r"[.!?;\n]|\b(?:а|но|зато|лучше|желательно|хочу|пусть|чтобы|нужен|нужна|нужно|можно)\b"
    r"|(?:\bи\s+)?\b(?:с|со|про|о)\s+",
    re.I,
)
_POSTFIX = re.compile(r"\s+не\s+(?:предлагать|предлагайте|надо|нужны)\b", re.I)
_PREFIX = re.compile(r"(?:(?:фильм\w*|кино|сцен\w*|про|с|со|явн\w*|жестоких|откровенных|психологическ\w*)\s+)*", re.I)
_CONNECTOR = re.compile(r",?\s*(?:а|но|зато)\s+(?!не\b|без\b)", re.I)
_LIST = re.compile(r",\s*(?:(?:и|или|ни)\s+)?", re.I)


@dataclass(frozen=True)
class ExclusionQuery:
    positive: str
    restrictions: tuple[Restriction, ...]


def _terms(text: str) -> tuple[Restriction, ...]:
    return tuple(_RULES[m.lastindex - 1] for m in _TERM.finditer(text) if m.lastindex)


def _clause_end(text: str, marker: re.Match[str]) -> int:
    prefix = _PREFIX.match(text, marker.end())
    pos = prefix.end() if prefix else marker.end()
    term = _TERM.match(text, pos)
    bare = marker[0].strip().lower() == "не"
    if bare and not term:
        return marker.end()

    boundary = _BOUNDARY.search(text, pos)
    end = boundary.start() if boundary else len(text)
    # In "без крови триллер" the second noun is outside the exclusion.
    if term and _TERM.match(text[term.end() : end].lstrip()):
        return term.end()
    # Commas can also separate prohibited terms or introduce an explanation.
    for separator in _LIST.finditer(text, pos, end):
        if not bare and _TERM.match(text, separator.end()):
            continue
        if not re.match(r"где\b", text[separator.end() :], re.I):
            return separator.start()
    return end


def parse_exclusions(query: str) -> ExclusionQuery:
    """Mask quoted titles without changing offsets into the original request."""
    text = _QUOTES.sub(lambda m: "#" * len(m[0]), query)
    restrictions = []
    parts = []
    start = 0
    for marker in _MARKER.finditer(text):
        if marker.start() < start:
            continue
        end = _clause_end(text, marker)
        clause = text[marker.end() : end]
        if not clause.strip():
            continue
        rules = _terms(clause) or (Restriction(""),)
        if re.match(r"\s*(?:откровенных\s+|жестоких\s+)?сцен(?:ы|ами|у|а)?\b", clause, re.I):
            rules = tuple(replace(rule, scene_only=True) for rule in rules)
        restrictions.extend(rules)
        parts.append(query[start : marker.start()].rstrip(" ,"))
        connector = _CONNECTOR.match(text, end)
        start = connector.end() if connector else end
    parts.append(query[start:])
    positive = " ".join(parts) if restrictions else query

    masked = _QUOTES.sub(lambda m: "#" * len(m[0]), positive)
    for term in reversed(list(_TERM.finditer(masked))):
        if suffix := _POSTFIX.match(masked, term.end()):
            restrictions.extend(_terms(term[0]))
            positive = positive[: term.start()] + positive[suffix.end() :]
    if not restrictions:
        return ExclusionQuery(query, ())
    positive = re.sub(r"\s+([,.!?])", r"\1", positive.strip(" ,.!?;\n"))
    positive = re.sub(r"^и\s+|\s+и$", "", positive, flags=re.I)
    return ExclusionQuery(positive.strip() or "фильм", tuple(dict.fromkeys(restrictions)))


@dataclass(frozen=True)
class ExclusionAssessment:
    violated: bool
    uncertain: bool
    penalty: float


# Treat "без крови и насилия" as a list. Do not infer a scene from a
# metaphor or a character talking about a genre.
_ABSENCE = re.compile(r"\b(?:без|нет|не|никаких)\s+(?:сцен\w*\s+)?(?:\w+(?:,\s*|\s+и\s+))*$", re.I)
_AMBIGUOUS = re.compile(r"\b(?:по|группа|узы|голос|родство|любитель\w*|фанат\w*|смотрит|снимает|снимают|снять|боится)\s+$", re.I)


_DEPICTION = re.compile(r"\b(?:сцен\w*|кадр\w*|эпизод\w*|показан\w*|показыва\w*)\s+(?:\w+\s+){0,3}$", re.I)


def assess_exclusions(movie: Movie, restrictions: tuple[Restriction, ...]) -> ExclusionAssessment:
    """Return the fraction of unresolved constraints as a penalty for ranking."""
    unknown = 0
    for rule in restrictions:
        if not rule.pattern:
            unknown += 1
            continue
        pattern = re.compile(rf"\b(?:{rule.pattern})\b", re.I)
        if not rule.scene_only and any(
            (rule.genre_id is not None and genre.id == rule.genre_id) or pattern.fullmatch(genre.name) for genre in movie.genres
        ):
            return ExclusionAssessment(True, False, 0.0)
        if rule.genre_id is not None and movie.genres and not rule.topic and not rule.scene_only:
            continue
        found_absence = False
        for match in pattern.finditer(movie.overview):
            before = movie.overview[: match.start()]
            after = movie.overview[match.end() :]
            if _ABSENCE.search(before) or re.match(r"\s+нет\b", after, re.I):
                found_absence = True
            elif rule.scene_only and not (_DEPICTION.search(before) or "сцен" in match[0].lower()):
                # A past event in a synopsis need not appear on screen.
                continue
            elif not _AMBIGUOUS.search(before):
                return ExclusionAssessment(True, False, 0.0)
        unknown += not found_absence
    return ExclusionAssessment(False, bool(unknown), unknown / len(restrictions) if unknown else 0.0)


# Rank units keep the penalty independent of the branch-specific score scale.
_MAX_RANK_PENALTY = 3


class ExclusionPipeline:
    def __init__(self, pipeline: SearchPipeline, *, parsed: ExclusionQuery | None = None, defer_penalty: bool = False) -> None:
        self._parsed = parsed
        self._defer_penalty = defer_penalty
        self._pipeline = pipeline

    def search(self, query: str, *, filters: Filters, candidate_limit: int, strategy: SearchStrategy) -> RetrievalResult:
        parsed = self._parsed or parse_exclusions(query)
        result = self._pipeline.search(parsed.positive, filters=filters, candidate_limit=candidate_limit, strategy=strategy)
        if not parsed.restrictions:
            return result

        ranked = []
        uncertain = False
        for rank, candidate in enumerate(result.candidates):
            assessment = assess_exclusions(candidate.movie, parsed.restrictions)
            if not assessment.violated:
                uncertain |= assessment.uncertain
                if self._defer_penalty:
                    ranked.append((rank, replace(candidate, exclusion_penalty=assessment.penalty)))
                else:
                    ranked.append((rank + _MAX_RANK_PENALTY * assessment.penalty, candidate))
        warnings = result.warnings.copy()
        if uncertain:
            warnings.append(Warning("EXCLUSION_UNCERTAIN", "По части фильмов недостаточно данных для проверки исключений."))
        ranked.sort(key=lambda item: item[0])
        return RetrievalResult([candidate for _, candidate in ranked], result.strategy_used, warnings)
