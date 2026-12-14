"""Multi-objective search on the verified #34 development snapshot only."""

import argparse
import csv
import json
import sqlite3
import sys
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from statistics import fmean

import optuna

from judge_rankings import DEFAULT_CACHE, ROOT, build_pool, grade_pool, summarize, write_json
from movie_eval.judge import THRESHOLD, CodexJudge, K, VerdictCache, digest

RECOMMENDER = ROOT.parent / "recommender"
sys.path.insert(0, str(RECOMMENDER))
sys.path.insert(0, str(RECOMMENDER / "src"))
from scripts.dev_pool import DEV, export, load  # noqa: E402

SEED = 35019
TRIALS = 64
MANUAL = dict(retrieval=1.0, genre=0.35, exclusion=0.2, mood=0.2, quality=0.1, popularity=0.1, rrf_bm25=1.0, rrf_e5=1.0)
RANGES = {
    "genre": (0, 1, 0.05),
    "exclusion": (0, 1, 0.05),
    "mood": (0, 1, 0.05),
    "quality": (0, 1, 0.05),
    "rrf_bm25": (0.97, 1.03, 0.01),
}
OUTPUT = ROOT / "results/pareto35.json"


def experiment(
    replay: Callable[[dict[str, float]], dict],
    groups: dict[str, str],
    cache: VerdictCache,
    max_new: int,
    trials: int = TRIALS,
) -> dict:
    # Ask the entire batch before telling Optuna so every trial sees the same IDCG.
    study = optuna.create_study(directions=["maximize", "maximize"], sampler=optuna.samplers.RandomSampler(seed=SEED))
    study.enqueue_trial({k: MANUAL[k] for k in RANGES})
    batch = {}
    snapshots = {}
    for i in range(trials + 1):
        trial = study.ask()
        weights = MANUAL | {k: trial.suggest_float(k, low, high, step=step) for k, (low, high, step) in RANGES.items()}
        name = f"trial{i:02}" if i else "manual"
        batch[name] = (trial, weights)
        snapshot = replay(weights)
        if [r["query_id"] for r in snapshot["requests"]] != list(groups):
            raise ValueError("Expected development queries in split order")
        for request in snapshot["requests"]:
            request.pop("ranking", None)
        snapshots[name] = snapshot

    pools, rankings = build_pool(snapshots)
    judgments = grade_pool(pools, cache, max_new)
    scores = summarize(pools, rankings, judgments)
    results = {}
    for name, (trial, weights) in batch.items():
        score = scores[name]
        rows = score.pop("queries")
        study.tell(trial, [score["precision_at_5"], score["ndcg_at_5"]])
        subsets = {}
        for group in sorted(set(groups.values())):
            subset = [row for row in rows if groups[row["query_id"]] == group]
            subsets[group] = {metric: fmean(row[metric] for row in subset) for metric in score}
        results[name] = dict(weights=weights, **score, subsets=subsets, ranking_hash=digest(rankings[name]))

    names = list(batch)
    grades = {qid: {mid: v.relevance for mid, v in pool.items()} for qid, pool in judgments.items()}
    return dict(
        seed=SEED,
        trials=trials,
        ranges=RANGES,
        optuna=optuna.__version__,
        judge_version=cache.judge.version,
        pairs=sum(map(len, pools.values())),
        grades_hash=digest(grades),
        max_possible_hits=sum(min(K, sum(g >= THRESHOLD for g in pool.values())) for pool in grades.values()),
        front=[names[t.number] for t in study.best_trials],
        results=results,
    )


def dev_groups(path: Path) -> dict[str, str]:
    rows = [json.loads(line) for line in path.read_bytes().splitlines()]
    groups = {r["query_id"]: r["group"] for r in rows}
    if len(rows) != 30 or len(groups) != 30 or any(r["split"] != "dev" for r in rows):
        raise ValueError("Expected exactly 30 distinct dev queries")
    return groups


def write_trials(path: Path, report: dict) -> None:
    """Keep all scores and exact weights portable without exporting any cards or verdicts."""
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream, lineterminator="\n")
        writer.writerow(
            ["name", "pareto", *MANUAL, "precision_at_5", "ndcg_at_5", "legacy_p", "legacy_ndcg", "synthetic_p", "synthetic_ndcg"]
        )
        for name, result in report["results"].items():
            scores = [result, result["subsets"]["legacy"], result["subsets"]["synthetic"]]
            writer.writerow(
                [
                    name,
                    int(name in report["front"]),
                    *(result["weights"][k] for k in MANUAL),
                    *(row[k] for row in scores for k in ("precision_at_5", "ndcg_at_5")),
                ]
            )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--max-new", type=int, default=0)
    args = parser.parse_args()
    if args.max_new < 0:
        parser.error("Expected nonnegative judge budget")
    groups = dev_groups(DEV)
    if list(groups.values()).count("legacy") != 20 or list(groups.values()).count("synthetic") != 10:
        parser.error("Expected 20 legacy and 10 synthetic queries")
    pool = load()
    if any(getattr(pool.search, k + "_weight") != v for k, v in MANUAL.items()):
        parser.error("Expected the #34 manual configuration")
    with closing(sqlite3.connect(DEFAULT_CACHE)) as db:
        cache = VerdictCache(db, CodexJudge())
        try:
            report = experiment(lambda weights: export(pool, **weights), groups, cache, args.max_new)
        except ValueError as error:
            parser.error(str(error))
        print(f"New judgments: {cache.calls}, cache hits: {cache.hits}")
    report.update(index_id=pool.index_id, dev_sha256=pool.dev_sha256, dataset_sha256=pool.dataset_sha256)
    write_json(OUTPUT, report)
    write_trials(OUTPUT.with_suffix(".csv"), report)
    print(report["front"], OUTPUT)


if __name__ == "__main__":
    main()
