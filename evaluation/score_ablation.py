"""Evaluate only the union of the #37 top fives with one shared IDCG per query."""

import argparse
import csv
import json
import sqlite3
from contextlib import closing
from statistics import fmean

from ablation_dev import DATASET, INDEX, NAMES, OUT, cases, variant
from judge_rankings import DEFAULT_CACHE, MovieFilters, build_pool, grade_pool, summarize, write_json
from movie_eval.judge import THRESHOLD, CodexJudge, VerdictCache, digest
from profile_dev import DEV_SHA
from score_depth import front, p95

REFERENCES = {"full": "depth36-trial06-wide-5", "dynamic": "depth36-trial06-dynamic-5", "baseline": "baseline-dev-v1"}
METRICS = ("precision_at_5", "ndcg_at_5", "p95_ms", "peak_mib", "short")
JUDGE_VERSION = "9c97ae43cb79cb6a0a3209f17553f100fcee06322981f26fdf4f0ce1d124beb0"


def read(name: str) -> dict:
    return json.loads((OUT / f"{name}.json").read_bytes())


def comparison() -> tuple[dict, dict]:
    snapshots = {name: read(f"dev37-{name}") for name in NAMES}
    dev = cases()
    for name, data in snapshots.items():
        search = variant(name)
        if (data["index_id"], data["dataset_sha256"], data["dev_sha256"], data["search"]) != (
            INDEX,
            DATASET,
            DEV_SHA,
            search.model_dump(),
        ):
            raise ValueError(f"Unexpected snapshot version for {name}")
        for row, q in zip(data["requests"], dev, strict=True):
            if MovieFilters.from_dict(row["filters"]) != MovieFilters.from_dict(q["filters"]):
                raise ValueError("Unexpected dev filters")
            if (row["query_id"], row["query"], row["depth"]) != (q["query_id"], q["query"], search.min_candidates):
                raise ValueError("Unexpected dev query or depth")
            if len({m["movie_id"] for m in row["items"]}) != len(row["items"]):
                raise ValueError("Duplicate ID")
    pools, rankings = build_pool(snapshots)
    for name, path in REFERENCES.items():
        _, check = build_pool({"reference": read(path), name: snapshots[name]})
        if check["reference"] != check[name]:
            raise ValueError(f"Changed ranking compared with {path}")
    return pools, rankings


def cost(data: dict, expected: list[list[int]]) -> dict:
    rows = data["rows"]
    if data["threads"] != 1 or len(data["cpu"]) != 1 or [r["ids"] for r in rows] != expected * 2:
        raise ValueError("Expected two identical passes on one CPU")
    if any(r["status"] != 200 or "RETRIEVAL_DEGRADED" in r["warnings"] for r in rows):
        raise ValueError("Failed or degraded response")
    return dict(
        p95_ms=p95([r["ms"] for r in rows]),
        peak_mib=max(sum(r["memory"].values()) for r in rows),
        short=sum(len(r["ids"]) < 5 for r in rows),
        single=sum(r["strategy"] != "hybrid" for r in rows),
        over_second=sum(r["ms"] > 1000 for r in rows),
        samples=len({r["sample"] for r in rows}),
        max_age_s=max(r["age"] for r in rows),
    )


def evaluate(max_new: int, profile: bool) -> None:
    pools, rankings = comparison()
    with closing(sqlite3.connect(DEFAULT_CACHE)) as db:
        cache = VerdictCache(db, CodexJudge())
        if cache.judge.version != JUDGE_VERSION:
            raise ValueError("Unexpected judge protocol")
        print("pairs", sum(map(len, pools.values())), flush=True)
        judgments = grade_pool(pools, cache, max_new)
        print("calls", cache.calls, "hits", cache.hits)
    grades = {qid: {mid: v.relevance for mid, v in group.items()} for qid, group in judgments.items()}
    scores = summarize(pools, rankings, judgments)
    pareto = front(scores)
    rows = []
    for name, score in scores.items():
        queries = score.pop("queries")
        hits = [sum(m["relevance"] >= THRESHOLD for m in q["items"]) for q in queries]
        row = dict(
            name=name,
            **score,
            hits=sum(hits),
            legacy_hits=sum(hits[:20]),
            synthetic_hits=sum(hits[20:]),
            legacy_ndcg=fmean(q["ndcg_at_5"] for q in queries[:20]),
            synthetic_ndcg=fmean(q["ndcg_at_5"] for q in queries[20:]),
            pareto=int(name in pareto),
            changed=sum(a != b for a, b in zip(rankings[name], rankings["full"], strict=True)),
            ids_sha256=digest([ids for _, ids in rankings[name]]),
        )
        if profile:
            data = read(f"cost37-{name}")
            if data["search"] != variant(name).model_dump():
                raise ValueError("Profile settings mismatch")
            row.update(cost(data, [ids for _, ids in rankings[name]]))
        rows.append(row)
    for row in rows:
        for key in METRICS:
            if key in row:
                row[f"delta_{key}"] = row[key] - rows[0][key]
        print(row["name"], row["hits"], row["ndcg_at_5"], row["changed"])
    report = dict(
        index_id=INDEX,
        dataset_sha256=DATASET,
        dev_sha256=DEV_SHA,
        judge_version=cache.judge.version,
        pairs=sum(map(len, grades.values())),
        max_hits=sum(min(5, sum(g >= THRESHOLD for g in group.values())) for group in grades.values()),
        grades_sha256=digest(grades),
        rows=rows,
    )
    write_json(OUT / "ablation37.json", report)
    if profile:
        with (OUT / "ablation37.csv").open("w", encoding="utf8", newline="") as file:
            writer = csv.DictWriter(file, fieldnames=list(rows[0]), lineterminator="\n")
            writer.writeheader()
            writer.writerows(rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--max-new", type=int, default=0)
    parser.add_argument("--profile", action="store_true")
    args = parser.parse_args()
    if args.max_new < 0:
        parser.error("Expected nonnegative budget")
    evaluate(args.max_new, args.profile)
