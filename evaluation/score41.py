"""Recalculate #41 from the published pool, without a model, database or network."""

import argparse
import csv
import json
from pathlib import Path
from statistics import fmean

from movie_eval.judge import THRESHOLD, K, Verdict
from movie_eval.metrics import ranking_metrics

ROOT = Path(__file__).resolve().parent
POOL = ROOT / "reports/holdout41.csv"
VERSIONS = ("baseline", "ablation37")


def export(source: Path) -> None:
    data = json.loads(source.read_text(encoding="utf8"))
    if (
        data["threshold"] != THRESHOLD
        or data["k"] != K
        or data["judge_version"] != ("9c97ae43cb79cb6a0a3209f17553f100fcee06322981f26fdf4f0ce1d124beb0")
    ):
        raise ValueError("Different judge or grading protocol")
    rows = {}
    for name in VERSIONS:
        for q in data["scores"]["holdout41-" + name]["queries"]:
            for rank, item in enumerate(q["items"], 1):
                key = q["query_id"], item["movie_id"]
                row = rows.setdefault(key, dict(query_id=q["query_id"], **item))
                if name in row or any(row[k] != v for k, v in item.items()):
                    raise ValueError(f"Duplicate or conflicting movie: {key}")
                row[name] = rank
    with POOL.open("w", encoding="utf8", newline="") as stream:
        writer = csv.DictWriter(
            stream, fieldnames=["query_id", "movie_id", *VERSIONS, "relevance", "title", "reason"], lineterminator="\n"
        )
        writer.writeheader()
        writer.writerows(rows.values())


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--export", type=Path, help="Create the CSV from judge_rankings.py output")
    args = parser.parse_args()
    if args.export:
        export(args.export)
    queries = [f"{group}{i:02d}" for group in "RT" for i in range(1, 11)]
    pools = {qid: {} for qid in queries}
    ranks = {qid: {v: {} for v in VERSIONS} for qid in queries}
    with POOL.open(encoding="utf8", newline="") as stream:
        for row in csv.DictReader(stream):
            qid, mid = row["query_id"], int(row["movie_id"])
            if mid in pools[qid] or not any(row[v] for v in VERSIONS):
                raise ValueError("Duplicate or unranked pair")
            verdict = Verdict.parse(json.dumps(dict(relevance=int(row["relevance"]), reason=row["reason"])))
            pools[qid][mid] = verdict.relevance
            for version in VERSIONS:
                if row[version]:
                    rank = int(row[version])
                    if rank in ranks[qid][version]:
                        raise ValueError("Duplicate position")
                    ranks[qid][version][rank] = mid
    scores = {}
    for qid in queries:
        values = []
        for ranking in ranks[qid].values():
            if sorted(ranking) != list(range(1, K + 1)):
                raise ValueError(f"Incomplete published ranking for {qid}")
            metrics = ranking_metrics([ranking[i] for i in sorted(ranking)], pools[qid], K, THRESHOLD)
            values.extend([metrics["precision_at_k"], metrics["ndcg_at_k"]])
        scores[qid] = values
    print("| ID | Пар | P B | NDCG B | P F | NDCG F |")
    print("| --- | ---: | ---: | ---: | ---: | ---: |")
    for label, group in [(q, [q]) for q in queries] + [("R", queries[:10]), ("T", queries[10:]), ("R+T", queries)]:
        averages = [f"{100 * fmean(scores[q][i] for q in group):.2f}" for i in range(4)]
        print("|", label, "|", sum(len(pools[q]) for q in group), "|", " | ".join(averages), "|")


if __name__ == "__main__":
    main()
