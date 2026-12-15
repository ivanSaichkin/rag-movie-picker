"""Rescore #23, #35 and #36 against one union of dev top fives."""

import argparse
import csv
import json
import math
import sqlite3
from contextlib import closing
from statistics import fmean, median

from depth_dev import OUT, POLICIES, ROOT, SIZES, TRIALS, WEIGHTS, cases, settings
from judge_rankings import DEFAULT_CACHE, MovieFilters, build_pool, grade_pool, matches_filters, summarize, write_json
from movie_eval.judge import THRESHOLD, CodexJudge, VerdictCache, digest

from scripts.dev_pool import export, load  # isort: skip


def front(scores: dict) -> list[str]:
    pairs = {name: (v["precision_at_5"], v["ndcg_at_5"]) for name, v in scores.items()}
    return [name for name, (p, n) in pairs.items() if not any(x >= p and y >= n and (x > p or y > n) for x, y in pairs.values())]


def proxies(rows: list[dict], start: int) -> dict:
    signals = [s for r in rows for s in r["signals"][start:]]
    genre = [s["genre"] for s in signals if s["genre"] is not None]
    return dict(
        count=len(signals),
        genre_count=len(genre),
        genre=fmean(genre) if genre else None,
        penalized=fmean(s["penalty"] > 0 for s in signals) if signals else None,
        both=fmean(s["both"] for s in signals) if signals else None,
    )


def top_five(snapshot: dict, size: int, depth: int) -> dict:
    requests = []
    for r, q in zip(snapshot["requests"], cases(), strict=True):
        ids = [m["movie_id"] for m in r["items"]]
        filters = MovieFilters.from_dict(q["filters"])
        if (r["query_id"], r["query"], r["requested_k"], r["depth"]) != (q["query_id"], q["query"], size, depth):
            raise ValueError("Unexpected request or depth")
        if len(ids) != len(set(ids)) or len(ids) > size or len(ids) != len(r["signals"]):
            raise ValueError("Invalid list")
        if not all(matches_filters(m, filters) for m in r["items"]):
            raise ValueError("Filter violation")
        requests.append(dict(r, requested_k=5, items=r["items"][:5]))
    return dict(snapshot, requests=requests)


def quality(max_new: int) -> dict:
    pool = load()
    snapshots = {"baseline": json.loads((OUT / "baseline-dev-v1.json").read_bytes())}
    metadata = snapshots["baseline"]["metadata"]
    if metadata["index"]["index_id"] != pool.index_id or metadata["dev_sha256"] != pool.dev_sha256:
        raise ValueError("Baseline belongs to a different index or split")
    with (ROOT / "reports/pareto35.csv").open(encoding="utf8") as file:
        for record in csv.DictReader(file):
            data = export(pool, **{k: float(record[k]) for k in WEIGHTS})
            for r in data["requests"]:
                del r["ranking"]
            snapshots[record["name"]] = data
    stats = {}
    for trial in TRIALS:
        for policy, (minimum, multiplier, cap) in POLICIES.items():
            for size in SIZES:
                name = f"{trial}-{policy}-{size}"
                data = json.loads((OUT / f"depth36-{name}.json").read_bytes())
                if data["index_id"] != pool.index_id or data["search"] != settings(pool.search, trial, policy).model_dump():
                    raise ValueError("Unexpected index or settings")
                depth = min(cap, max(minimum, multiplier * size))
                snapshots[name] = top_five(data, size, depth)
                rows = data["requests"]
                stats[name] = dict(
                    depth=depth,
                    entire=proxies(rows, 0),
                    tail=proxies(rows, 5),
                    ids_hash=digest([[m["movie_id"] for m in r["items"]] for r in rows]),
                )
    pools, rankings = build_pool(snapshots)
    for trial in TRIALS:
        if rankings[trial] != rankings[f"{trial}-default-5"]:
            raise ValueError("Fresh default run differs from #35")
    with closing(sqlite3.connect(DEFAULT_CACHE)) as db:
        cache = VerdictCache(db, CodexJudge())
        judgments = grade_pool(pools, cache, max_new)
        print("calls", cache.calls, "hits", cache.hits)
    scores = summarize(pools, rankings, judgments)
    for score in scores.values():
        queries = score.pop("queries")
        score.update(
            hits=sum(i["relevance"] >= THRESHOLD for q in queries for i in q["items"]),
            legacy_p=fmean(q["precision_at_5"] for q in queries[:20]),
            synthetic_p=fmean(q["precision_at_5"] for q in queries[20:]),
        )
    grades = {qid: {mid: v.relevance for mid, v in group.items()} for qid, group in judgments.items()}
    return dict(
        baseline_ids_hash=digest([ids for _, ids in rankings["baseline"]]),
        index_id=pool.index_id,
        dev_sha256=pool.dev_sha256,
        judge_version=cache.judge.version,
        grades_hash=digest(grades),
        pairs=sum(map(len, grades.values())),
        max_hits=sum(min(5, sum(g >= THRESHOLD for g in a.values())) for a in grades.values()),
        front={k: front({n: s for n, s in scores.items() if n.endswith(f"-{k}") or (k == 5 and n not in stats)}) for k in SIZES},
        scores=scores,
        stats=stats,
    )


def p95(values: list[float]) -> float:
    return sorted(values)[math.ceil(len(values) * 0.95) - 1]


def performance(report: dict) -> dict:
    result = {}
    for trial in ("baseline", "native", *TRIALS):
        keys = [
            f"{policy}-{size}"
            for policy in (POLICIES if trial in TRIALS else ["default"])
            for size in (SIZES if trial != "native" else [5])
        ]
        for key in keys:
            name = f"{trial}-{key}"
            data = json.loads((OUT / f"cost36-{name}.json").read_bytes())
            rows = data["rows"]
            k = int(key.split("-")[-1])
            if len(rows) != 60:
                raise ValueError("Expected two complete passes")
            if trial in TRIALS or k == 5:
                expected = report["stats"][name]["ids_hash"] if trial in TRIALS else report["baseline_ids_hash"]
                for offset in (0, 30):
                    if digest([r["ids"] for r in rows[offset : offset + 30]]) != expected:
                        raise ValueError(f"Live ranking mismatch {name}")
            times = [r["ms"] for r in rows]
            peak = max(rows, key=lambda r: sum(r["memory"].values()))["memory"]
            result[name] = dict(
                n=len(times),
                errors=sum(r.get("status", 200) != 200 for r in rows),
                threads=data["threads"],
                cpu_count=len(data["cpu"]),
                p95_ms=p95(times),
                median_ms=median(times),
                over_second=sum(t > 1000 for t in times),
                peak_mib=sum(peak.values()),
                components=peak,
                docker_samples=len({r["sample"] for r in rows}),
                max_age_s=max(r["age"] for r in rows),
                short=sum(len(r["ids"]) < k for r in rows),
                warned_short=sum(len(r["ids"]) < k and "FEWER_RESULTS" in r["warnings"] for r in rows),
                single=sum(r["strategy"] != "hybrid" for r in rows),
                degraded=sum("RETRIEVAL_DEGRADED" in r["warnings"] for r in rows),
                **{stage + "_p95_ms": p95([r["stages"].get(stage, 0) for r in rows]) for stage in ("encode", "store")},
            )
    return result


def idle_probe() -> dict:
    data = json.loads((OUT / "cost36-idle-default-5.json").read_bytes())
    rows = data["rows"]
    if len(rows) != 24 or any(a["ids"] != b["ids"] for a, b in zip(rows[::2], rows[1::2], strict=True)):
        raise ValueError("Expected twelve identical pairs")
    return {
        name: dict(
            median_ms=median(r["ms"] for r in group),
            max_ms=max(r["ms"] for r in group),
            max_encode_ms=max(r["stages"]["encode"] for r in group),
            max_store_ms=max(r["stages"]["store"] for r in group),
        )
        for name, group in [("idle", rows[::2]), ("immediate", rows[1::2])]
    }


def write_table(report: dict) -> None:
    rows = []
    for name, score in report["scores"].items():
        stats = report["stats"].get(name)
        size = int(name.split("-")[-1]) if stats else 5
        row = dict(name=name, k=size, depth=stats["depth"] if stats else 30, pareto=int(name in report["front"][size]), **score)
        if stats:
            for part in ("entire", "tail"):
                row.update({part + "_" + key: value for key, value in stats[part].items()})
        rows.append(row)
    with (OUT / "depth36.csv").open("w", encoding="utf8", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=list(rows[-1]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    if "performance" in report:
        with (OUT / "cost36.csv").open("w", encoding="utf8", newline="") as file:
            costs = [
                dict(name=name, **{k: v for k, v in row.items() if k != "components"}, **row["components"])
                for name, row in report["performance"].items()
            ]
            writer = csv.DictWriter(file, fieldnames=list(costs[0]), lineterminator="\n")
            writer.writeheader()
            writer.writerows(costs)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--max-new", type=int, default=0)
    parser.add_argument("--profile", action="store_true")
    args = parser.parse_args()
    if args.max_new < 0:
        parser.error("Expected a nonnegative judge budget")
    report = quality(args.max_new)
    if args.profile:
        report["performance"] = performance(report)
        report["idle_probe"] = idle_probe()
    write_json(OUT / "depth36.json", report)
    write_table(report)
    print(report["front"])
