"""Soft genre preferences for the TMDB catalog."""

import re
from dataclasses import dataclass

from movie_rag.models import Candidate

# TMDB ids are stable across Russian and English catalog labels.
_PATTERNS = {
    12: r"приключени\w*|приключенческ\w*",
    14: r"фэнтези|фентези|фэнтезийн\w*",
    16: r"мульт(?:ик\w*|фильм\w*|ы)?|анимаци\w*",
    18: r"драм(?:а|ы|у|е|ой|ами|ах|атическ\w*)?",
    27: r"ужас(?:ы|ов|ами|ах)|ужастик\w*|хорр?ор\w*|слэшер\w*",
    28: r"боевик\w*|экш[еэ]?н\w*",
    35: r"комеди\w*",
    36: r"историческ\w*",
    37: r"вестерн\w*",
    53: r"триллер\w*",
    80: r"криминал\w*",
    99: r"документал\w*",
    878: r"фантастик\w*|фантастическ\w*|sci-fi",
    9648: r"детектив\w*|мистик\w*|мистическ\w*",
    10402: r"музыкальн\w*|мюзикл\w*",
    10749: r"романти\w*|мелодрам\w*",
    10751: r"семейн\w*",
    10752: r"военн\w*|(?:о|про) войн[еу]",
    10770: r"телефильм\w*",
}
_GENRES = re.compile("|".join(rf"(?P<g{key}>{pattern})" for key, pattern in _PATTERNS.items()))
_TOKEN = re.compile(r'«[^»]*»|"[^"]*"|“[^”]*”|не только\b|sci-fi|(?:о|про) войн[еу]|\w+|[.!?;,/\n]|(?<!\w)[-−]')
_POSTFIX = re.compile(r"\s+не\s+(?:предлагай(?:те)?|предлагать|надо|нуж\w*|хочу|люблю)\b")
type GenreGroups = tuple[frozenset[int], ...]


def parse_genres(text: str) -> GenreGroups:
    """Each alternative is a conjunction of preferred genres."""
    groups: list[set[int]] = []
    negative = alternative = False
    normalized = text.lower().replace("ё", "е")
    for word in _TOKEN.finditer(normalized):
        token = word[0]
        if token in {
            "без",
            "не",
            "ни",
            "кроме",
            "исключая",
            "исключить",
            "никаких",
            "никакой",
            "никакого",
            "необязательно",
            "-",
            "−",
        }:
            negative = True
        elif token in {".", "!", "?", ";", "\n", "но", "а", "зато", "лучше", "желательно", "можно"}:
            negative = False
        elif token in {"или", "либо", "/"} and not negative:
            alternative = True
        elif not negative and (match := _GENRES.fullmatch(token)):
            if _POSTFIX.match(normalized, word.end()):
                continue
            if not groups or alternative:
                groups.append(set())
            groups[-1].add(int(match.lastgroup[1:]))
            alternative = False
    return tuple(dict.fromkeys(map(frozenset, groups)))


@dataclass(kw_only=True)
class GenreCandidate(Candidate):
    genre_groups: GenreGroups
    matched_genres: frozenset[int]
    supplemental_genre: int | None = None

    @property
    def match_fraction(self) -> float:
        return max(len(group & self.matched_genres) / len(group) for group in self.genre_groups)


def genre_candidate(candidate: Candidate, groups: GenreGroups, supplemental: int | None = None) -> GenreCandidate:
    ids = {genre.id for genre in candidate.movie.genres}
    return GenreCandidate(
        movie=candidate.movie,
        bm25_rank=candidate.bm25_rank,
        bm25_score=candidate.bm25_score,
        e5_rank=candidate.e5_rank,
        e5_score=candidate.e5_score,
        rrf_score=candidate.rrf_score,
        exclusion_penalty=candidate.exclusion_penalty,
        genre_groups=groups,
        matched_genres=frozenset.union(*groups) & ids,
        supplemental_genre=supplemental,
    )


def rank_genres(pool: list[GenreCandidate], groups: GenreGroups, limit: int) -> list[Candidate]:
    """Keep retrieval order for equal matches and reserve a slot per available alternative."""
    ordered = sorted(pool, key=lambda item: item.match_fraction, reverse=True)
    return cover_alternatives(ordered, groups, limit)


def cover_alternatives(ordered: list[Candidate], groups: GenreGroups, limit: int) -> list[Candidate]:
    reserved: list[GenreCandidate] = []
    if limit == 1 or len(groups) == 1:
        return list(ordered)
    for group in groups:
        if len(reserved) == limit:
            break
        if any(group <= item.matched_genres for item in reserved):
            continue
        representative = next(
            (item for item in ordered if isinstance(item, GenreCandidate) and group <= item.matched_genres), None
        )
        if representative is not None:
            reserved.append(representative)
    covered = {item.movie.movie_id for item in reserved}
    return reserved + [item for item in ordered if item.movie.movie_id not in covered]
