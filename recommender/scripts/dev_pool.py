"""Collect the 75k dev experiment and replay it without a model, store or server."""

import argparse
import hashlib
import json
from dataclasses import asdict, replace
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, PositiveInt

from movie_rag.config import SearchSettings, load_config
from movie_rag.diagnostics import Diagnostics, RankingTrace
from movie_rag.exclusions import ExclusionAssessment, assess_exclusions, parse_exclusions
from movie_rag.genres import genre_candidate, parse_genres
from movie_rag.models import Candidate, Filters, Genre, Movie, RecommendRequest, RecommendResponse, SearchHit, SearchStrategy
from movie_rag.query import prepare_query
from movie_rag.ranking.rrf import fuse_rrf
from movie_rag.ranking.weighted import Feature, FeatureProvider
from movie_rag.recommender import Recommender
from movie_rag.retrieval import BoundExamples, RetrievalPipeline, RetrievalResult

ROOT = Path(__file__).resolve().parents[2]
DEV = ROOT / "evaluation/goldenset/split_50/dev.jsonl"
RESULTS = ROOT / "evaluation/results"
POOL = RESULTS / "pool34.json"
SIGNALS = ("mood", "quality", "popularity")
WEIGHTS = {"retrieval", "genre", "exclusion", "rrf_bm25", "rrf_e5", *SIGNALS}


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Branch(Record):
    # Array position + 1 is the original branch rank, including the tail beyond fused top-N.
    count: int = Field(ge=0)
    hits: list[tuple[PositiveInt, FiniteFloat]]


class Search(Record):
    filters: Filters
    bm25: Branch
    e5: Branch


class Signals(Record):
    mood: FiniteFloat
    quality: FiniteFloat
    popularity: FiniteFloat


class Entry(Signals):
    movie: Movie
    exclusion: ExclusionAssessment
    genre: FiniteFloat


class Case(Record):
    query_id: str
    query: str
    filters: Filters
    limit: Literal[5]
    depth: PositiveInt
    bound_query: str
    positive: str
    searches: list[Search] = Field(min_length=1)
    entries: list[Entry]
    factors: Signals
    trace: RankingTrace
    selected: list[int]
    warnings: list[str]
    timings_ms: dict[str, float]


class Snapshot(Record):
    version: Literal["dev-hybrid-weighted-v1"]
    index_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    dataset_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    dev_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    movie_count: Literal[75000]
    genres: list[Genre]
    search: SearchSettings
    cases: list[Case] = Field(min_length=30, max_length=30)


def request(query: str, filters: Filters) -> RecommendRequest:
    return RecommendRequest(query, filters=filters, limit=5, strategy="hybrid", disable_llm=True, generate_explanations=False)


def scopes(filters: Filters, positive: str, limit: int) -> list[Filters]:
    groups = parse_genres(positive)
    result = [filters]
    if len(groups) > 1:
        for group in groups[:limit]:
            if len(group) == 1 and (not filters.genre_ids or group.intersection(filters.genre_ids)):
                extra = replace(filters, genre_ids=sorted(group))
                if extra not in result:
                    result.append(extra)
    return result


def collect_case(rec: Recommender, query_id: str, query: str, filters: Filters) -> Case:
    diag = Diagnostics()
    response = rec.recommend(request(query, filters), diagnostics=diag)
    warnings = [w.code for w in response.warnings]
    if diag.llm_calls or response.strategy_used != "hybrid" or "RETRIEVAL_DEGRADED" in warnings or diag.ranking is None:
        raise ValueError(f"Invalid reference run for {query_id}")

    # Only this local experiment accesses the assembled pipeline before RRF truncation.
    pipeline = rec._retrieval_pipeline
    if not isinstance(pipeline, RetrievalPipeline) or pipeline._movie_titles is None:
        raise ValueError("Expected hybrid pipeline with title binding")
    bound, text = pipeline.bind_examples(prepare_query(query.strip()))
    parsed = parse_exclusions(text)
    positive = parsed.positive
    if isinstance(bound, BoundExamples):
        fallback = bound.examples.positive and positive.casefold() == "фильм"
        examples = replace(bound.examples, text="" if fallback else positive)
    else:
        examples = pipeline._movie_titles.extract(positive)
    depth = diag.requested_candidate_limit
    movies = {}

    def branch(scope: Filters, sparse: bool) -> Branch:
        hits = pipeline._search_branch(examples, scope, depth, sparse=sparse)
        for hit in hits:
            movies[hit.movie.movie_id] = hit.movie
        return Branch(count=len(hits), hits=[(h.movie.movie_id, h.score) for h in hits])

    searches = [Search(filters=f, bm25=branch(f, True), e5=branch(f, False)) for f in scopes(filters, positive, 5)]
    pool = [Candidate(m) for m in movies.values()]
    features = {name: rec._features[name](positive, pool) for name in SIGNALS}
    factors = Signals(**{n: v.weight / getattr(rec._settings, n + "_weight") for n, v in features.items()})
    groups = parse_genres(positive)
    entries = []
    for item in pool:
        mid = item.movie.movie_id
        entries.append(
            Entry(
                movie=item.movie,
                genre=genre_candidate(item, groups).match_fraction if groups else 0,
                exclusion=assess_exclusions(item.movie, parsed.restrictions),
                quality=features["quality"].values[mid],
                popularity=features["popularity"].values[mid],
                mood=features["mood"].values[mid] if factors.mood else 0,
            )
        )
    return Case(
        query_id=query_id,
        query=query,
        filters=filters,
        limit=5,
        depth=depth,
        bound_query=text,
        positive=positive,
        searches=searches,
        entries=entries,
        factors=factors,
        trace=diag.ranking,
        selected=[i.movie.movie_id for i in response.items],
        warnings=warnings,
        timings_ms=diag.timings_ms,
    )


def collect() -> Snapshot:
    from movie_rag.main import QdrantClient, build_handler, read_manifest

    config = load_config(ROOT / "recommender/config.baseline.toml")
    if config.llm.enabled or not config.transformer.local_only or config.qdrant.url != "http://127.0.0.1:6333":
        raise ValueError("Expected local-only baseline configuration")
    search = SearchSettings(
        **(
            config.search.model_dump()
            | dict(
                rerank=True,
                movie_titles=True,
                query_preparer=True,
                genre_preferences=True,
                exclusions=True,
                mood_weight=0.2,
                quality_weight=0.1,
                popularity_weight=0.1,
            )
        )
    )
    path = config.index.state_dir / "manifest.json"
    manifest = read_manifest(path)
    raw = DEV.read_bytes()
    rows = [json.loads(line) for line in raw.splitlines()]
    if len(rows) != 30 or any(r["split"] != "dev" for r in rows) or manifest["catalog"]["movie_count"] != 75000:
        raise ValueError("Expected 30 dev queries and 75k movies")
    client = QdrantClient(url=config.qdrant.url, timeout=10)
    try:
        handler = build_handler(config.model_copy(update={"search": search}), path, client)
        cases = [collect_case(handler._recommender, r["query_id"], r["query"], Filters(**r["filters"])) for r in rows]
    finally:
        client.close()
    return Snapshot(
        version="dev-hybrid-weighted-v1",
        index_id=manifest["index_id"],
        dataset_sha256=manifest["dataset_sha256"],
        dev_sha256=hashlib.sha256(raw).hexdigest(),
        movie_count=75000,
        genres=manifest["catalog"]["genres"],
        search=search,
        cases=cases,
    )


class Replay:
    """Immutable search inputs; only the eight weights can change."""

    def __init__(self, case: Case, settings: SearchSettings) -> None:
        self.case = case
        self.settings = settings
        self.movies = {e.movie.movie_id: e.movie for e in case.entries}

    def bind_examples(self, query: str) -> tuple["Replay", str]:
        if query != prepare_query(self.case.query.strip()):
            raise ValueError("Query changed, collect again")
        return self, self.case.bound_query

    def search(self, query: str, *, filters: Filters, candidate_limit: int, strategy: SearchStrategy) -> RetrievalResult:
        search = next((s for s in self.case.searches if s.filters == filters), None)
        if search is None or query != self.case.positive or candidate_limit != self.case.depth or strategy != "hybrid":
            raise ValueError("Search inputs changed, collect again")

        def hits(branch: Branch) -> list[SearchHit]:
            return [SearchHit(self.movies[mid], score) for mid, score in branch.hits]

        return RetrievalResult(
            fuse_rrf(
                hits(search.bm25),
                hits(search.e5),
                limit=candidate_limit,
                k=self.settings.rrf_k,
                bm25_weight=self.settings.rrf_bm25_weight,
                e5_weight=self.settings.rrf_e5_weight,
            ),
            "hybrid",
        )


def providers(case: Case, settings: SearchSettings) -> dict[str, FeatureProvider]:
    result = {}
    for name in SIGNALS:
        weight = getattr(settings, name + "_weight") * getattr(case.factors, name)
        values = {e.movie.movie_id: getattr(e, name) for e in case.entries}
        saved = Feature(weight, values)
        result[name] = lambda query, pool, feature=saved: feature
    return result


def run_case(case: Case, settings: SearchSettings, diag: Diagnostics | None = None) -> RecommendResponse:
    rec = Recommender(
        Replay(case, settings), settings, movie_count=75000, features=providers(case, settings), query_preparer=prepare_query
    )
    return rec.recommend(request(case.query, case.filters), diagnostics=diag)


def verify(case: Case, settings: SearchSettings) -> None:
    if case.trace.version != "weighted-v1":
        raise ValueError("Incompatible ranking version")
    if [s.filters for s in case.searches] != scopes(case.filters, case.positive, case.limit):
        raise ValueError("Incomplete genre searches, collect again")
    ids = set()
    for search in case.searches:
        for branch in (search.bm25, search.e5):
            keys = {mid for mid, _ in branch.hits}
            if len(keys) != len(branch.hits) or len(keys) != branch.count or branch.count > case.depth:
                raise ValueError("Incomplete or duplicate branch ranks, collect again")
            ids.update(keys)
    if ids != {e.movie.movie_id for e in case.entries} or len(ids) != len(case.entries):
        raise ValueError("Incomplete candidate features, collect again")
    diag = Diagnostics()
    response = run_case(case, settings, diag)
    if case.selected != [i.movie.movie_id for i in response.items] or case.warnings != [w.code for w in response.warnings]:
        raise ValueError(f"Selection mismatch for {case.query_id}")
    if diag.ranking is None or [r.movie_id for r in diag.ranking.pool] != [r.movie_id for r in case.trace.pool]:
        raise ValueError(f"Ranking mismatch for {case.query_id}")
    for old, new in zip(case.trace.pool, diag.ranking.pool, strict=True):
        if (
            (old.input_rank, old.bm25_rank, old.e5_rank) != (new.input_rank, new.bm25_rank, new.e5_rank)
            or abs(old.final_score - new.final_score) > 1e-10
            or any(k not in old.features or abs(old.features[k] - v) > 1e-10 for k, v in new.features.items())
        ):
            raise ValueError(f"Feature mismatch for {case.query_id}")


def validate_snapshot(snapshot: Snapshot) -> None:
    raw = DEV.read_bytes()
    if hashlib.sha256(raw).hexdigest() != snapshot.dev_sha256:
        raise ValueError("Incompatible dev split, collect again")
    for case, line in zip(snapshot.cases, raw.splitlines(), strict=True):
        row = json.loads(line)
        if (case.query_id, case.query, case.filters) != (row["query_id"], row["query"], Filters(**row["filters"])):
            raise ValueError("Request changed, collect again")
        verify(case, snapshot.search)


def save(snapshot: Snapshot, path: Path) -> None:
    validate_snapshot(snapshot)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = snapshot.model_dump_json()
    digest = hashlib.sha256(payload.encode()).hexdigest()
    path.write_text('{"sha256":"' + digest + '","snapshot":' + payload + "}", encoding="utf8")


def load(path: Path = POOL) -> Snapshot:
    data = json.loads(path.read_bytes())
    snapshot = Snapshot.model_validate(data["snapshot"])
    if hashlib.sha256(snapshot.model_dump_json().encode()).hexdigest() != data["sha256"]:
        raise ValueError("Snapshot checksum mismatch, collect again")
    validate_snapshot(snapshot)
    return snapshot


def card(movie: Movie) -> dict:
    return dict(
        movie_id=movie.movie_id,
        title=movie.title,
        year=movie.year,
        rating=movie.rating,
        overview=movie.overview,
        genre_ids=[g.id for g in movie.genres],
        reason=None,
    )


def reweight(snapshot: Snapshot, **weights: float) -> SearchSettings:
    if unknown := weights.keys() - WEIGHTS:
        raise ValueError(f"Changing {sorted(unknown)} requires new collection")
    return SearchSettings(**(snapshot.search.model_dump() | {k + "_weight": v for k, v in weights.items()}))


def export(snapshot: Snapshot, **weights: float) -> dict:
    settings = reweight(snapshot, **weights)
    requests = []
    for case in snapshot.cases:
        diag = Diagnostics()
        response = run_case(case, settings, diag)
        requests.append(
            dict(
                query_id=case.query_id,
                query=case.query,
                filters={k: v for k, v in asdict(case.filters).items() if v is not None},
                requested_strategy="hybrid",
                requested_k=case.limit,
                generate_explanations=False,
                status="OK",
                mode=response.mode,
                strategy_used=response.strategy_used,
                items=[card(i.movie) for i in response.items],
                warnings=[w.code for w in response.warnings],
                ranking=asdict(diag.ranking),
            )
        )
    return dict(
        catalog=dict(genres=[asdict(g) for g in snapshot.genres], movie_count=snapshot.movie_count),
        requests=requests,
        search=settings.model_dump(),
        index_id=snapshot.index_id,
        dev_sha256=snapshot.dev_sha256,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["collect", "replay"])
    parser.add_argument("--pool", type=Path, default=POOL)
    parser.add_argument("--out", type=Path, default=RESULTS / "replay34.json")
    for name in sorted(WEIGHTS):
        parser.add_argument("--" + name.replace("_", "-"), type=float)
    args = parser.parse_args()
    weights = {k: v for k, v in vars(args).items() if k in WEIGHTS and v is not None}
    if args.pool.resolve() == args.out.resolve():
        parser.error("Separate snapshot and output paths required")
    if args.action == "collect":
        save(collect(), args.pool)
    snapshot = load(args.pool)
    result = export(snapshot, **weights)
    args.out.write_text(json.dumps(result, ensure_ascii=False), encoding="utf8")
    print(f"Verified {len(snapshot.cases)} cases, exported {args.out}")


if __name__ == "__main__":
    main()
