"""Capture top-five retrieval results and evaluate each query/movie pair independently."""

import argparse
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from statistics import fmean
from typing import Protocol

from movie_eval.client import RecommenderClient
from movie_eval.goldenset import CatalogMovie, GoldenQuery, MovieFilters, passes_filters
from movie_eval.judge import THRESHOLD, CodexJudge, K, VerdictCache, digest, pair_data
from movie_eval.metrics import ranking_metrics

ROOT = Path(__file__).resolve().parent
DEFAULT_QUERIES = ROOT / "goldenset/real_requests_ru/queries.jsonl"
DEFAULT_CACHE = ROOT / "results/verdicts.sqlite3"


class RetrievalClient(Protocol):
    disable_llm: bool

    def catalog(self) -> dict: ...

    def recommend(self, case: GoldenQuery, strategy: str, k: int, generate: bool) -> dict: ...


def write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def collect(client: RetrievalClient, queries: Path, strategy: str, count: int, offset: int) -> dict:
    client.disable_llm = True
    catalog = client.catalog()
    if strategy not in catalog["available_strategies"]:
        raise ValueError(f"Strategy unavailable: {strategy}")
    rows = [json.loads(line) for line in queries.read_text(encoding="utf-8").splitlines() if line.strip()]
    cases = [row for row in rows if row.get("kind", "normal") == "normal"][offset : offset + count]
    if count < 1 or offset < 0 or len(cases) != count:
        raise ValueError("Invalid range of ordinary queries")
    requests = []
    for row in cases:
        case = GoldenQuery(row["query_id"], row["query"], "", MovieFilters.from_dict(row.get("filters", {})), ())
        result = client.recommend(case, strategy, K, generate=False)
        validate_result(result)
        result["filters"]["genre_ids"] = list(case.filters.genre_ids)
        requests.append(result)
    return {"catalog": catalog, "requests": requests}


def validate_result(request: dict) -> None:
    if request["status"] != "OK" or request["strategy_used"] != request["requested_strategy"]:
        raise ValueError(f"Retrieval failed or degraded for {request['query_id']}")
    if request["requested_k"] != K or len(request["items"]) > K:
        raise ValueError("Expected at most five results with limit five")
    if request.get("generate_explanations") or request["mode"] not in {"retrieval_only", "empty"}:
        raise ValueError("Expected five requested positions without LLM reranking")


def matches_filters(movie: dict, filters: MovieFilters) -> bool:
    card = CatalogMovie(movie["movie_id"], movie["title"], frozenset(movie["genre_ids"]), movie["year"], movie["rating"])
    return passes_filters(card, filters)


def build_pool(snapshots: dict[str, dict]) -> tuple[dict, dict]:
    """Group identical query/movie pairs across strategies before using the judge."""
    pools = {}
    rankings = {}
    cases = None
    for name, snapshot in snapshots.items():
        genres = {g["id"]: g["name"] for g in snapshot["catalog"]["genres"]}
        current = {}
        rankings[name] = []
        for request in snapshot["requests"]:
            validate_result(request)
            qid = request["query_id"]
            if qid in current:
                raise ValueError("Duplicate query ID")
            current[qid] = (request["query"], request["filters"])
            filters = MovieFilters.from_dict(request["filters"])
            pool = pools.setdefault(qid, {})
            ids = []
            for movie in request["items"]:
                mid = movie["movie_id"]
                ids.append(mid)
                pair = pair_data(request, movie, genres)
                if mid in pool and pool[mid] != pair:
                    raise ValueError("Different cards for the same query/movie pair")
                if not matches_filters(movie, filters):
                    raise ValueError(f"Explicit filter violation: {qid}, movie {mid}")
                pool[mid] = pair
            rankings[name].append((qid, ids))
        if not current or (cases is not None and current != cases):
            raise ValueError("Use the same non-empty query set and filters in all snapshots")
        cases = current

    return pools, rankings


def grade_pool(pools: dict, cache: VerdictCache, max_new: int) -> dict:
    judgments = {}
    missing = 0
    for qid, pool in pools.items():
        judgments[qid] = {}
        for mid, pair in pool.items():
            verdict = cache.evaluate(pair, max_new)
            if verdict is None:
                missing += 1
            else:
                judgments[qid][mid] = verdict
    if missing:
        raise ValueError(f"{missing} unjudged pair(s). Cached verdicts are saved. Resume with --max-new N.")

    return judgments


def summarize(pools: dict, rankings: dict, judgments: dict) -> dict:
    scores = {}
    for name, ranking in rankings.items():
        rows = []
        for qid, ids in ranking:
            grades = {mid: v.relevance for mid, v in judgments[qid].items()}
            metrics = ranking_metrics(ids, grades, k=K, threshold=THRESHOLD)
            items = [
                {
                    "movie_id": mid,
                    "title": pools[qid][mid]["movie"]["title"],
                    "relevance": grades[mid],
                    "reason": judgments[qid][mid].reason,
                }
                for mid in ids
            ]
            rows.append(
                {
                    "query_id": qid,
                    "items": items,
                    "pool_size": len(grades),
                    "precision_at_5": metrics["precision_at_k"],
                    "ndcg_at_5": metrics["ndcg_at_k"],
                }
            )
        scores[name] = {
            "precision_at_5": fmean(r["precision_at_5"] for r in rows),
            "ndcg_at_5": fmean(r["ndcg_at_5"] for r in rows),
            "queries": rows,
        }
    return scores


def evaluate(snapshots: dict[str, dict], cache: VerdictCache, max_new: int) -> dict:
    """Use one common ideal ranking per query, independent of cache history."""
    pools, rankings = build_pool(snapshots)
    judgments = grade_pool(pools, cache, max_new)
    scores = summarize(pools, rankings, judgments)
    return {
        "judge": cache.judge.model,
        "judge_version": cache.judge.version,
        "k": K,
        "threshold": THRESHOLD,
        "idcg_pool": list(snapshots),
        "snapshot_hashes": {name: digest(data) for name, data in snapshots.items()},
        "scores": scores,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    capture = commands.add_parser("collect", help="Retrieve without LLM generation")
    capture.add_argument("--queries", type=Path, default=DEFAULT_QUERIES)
    capture.add_argument("--address", default="127.0.0.1:50051")
    capture.add_argument("--strategy", choices=["bm25", "transformer", "hybrid"], default="hybrid")
    capture.add_argument("--count", type=int, default=10)
    capture.add_argument("--offset", type=int, default=0)
    capture.add_argument("--out", type=Path, required=True)
    score = commands.add_parser("score", help="Score one or more snapshots using a shared pool")
    score.add_argument("snapshots", nargs="+", type=Path)
    score.add_argument("--cache", type=Path, default=DEFAULT_CACHE)
    score.add_argument("--max-new", type=int, default=0, help="Maximum new isolated Codex calls. Default: cache only.")
    score.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.command == "collect":
        if args.out.resolve() == args.queries.resolve():
            parser.error("Output must not overwrite the query set")
        with closing(RecommenderClient(args.address, 30)) as client:
            write_json(args.out, collect(client, args.queries, args.strategy, args.count, args.offset))
        return
    if args.max_new < 0 or len({p.stem for p in args.snapshots}) != len(args.snapshots):
        parser.error("Use a nonnegative budget and distinct snapshot names")
    if args.out.resolve() in {p.resolve() for p in [args.cache, *args.snapshots]}:
        parser.error("Output must not overwrite a snapshot or cache")
    snapshots = {path.stem: json.loads(path.read_text(encoding="utf-8")) for path in args.snapshots}
    args.cache.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(args.cache)) as db:
        cache = VerdictCache(db, CodexJudge())
        try:
            report = evaluate(snapshots, cache, args.max_new)
        except ValueError as error:
            parser.error(str(error))
        print(f"New judgments: {cache.calls}, cache hits: {cache.hits}")
    write_json(args.out, report)
    for name, score in report["scores"].items():
        print(f"{name}: Precision@5={score['precision_at_5']:.2%} NDCG@5={score['ndcg_at_5']:.2%}")


if __name__ == "__main__":
    main()
