"""Live dev-only depth sweep. Run collect in the recommender environment."""

import argparse
import csv
import json
import sys
from dataclasses import asdict, replace
from pathlib import Path

ROOT = Path(__file__).resolve().parent
RAG = ROOT.parent / "recommender"
OUT = ROOT / "results"
sys.path.insert(0, str(RAG))
sys.path.insert(0, str(RAG / "src"))
from scripts.dev_pool import WEIGHTS, Filters, SearchSettings, card, request  # noqa: E402

POLICIES = {
    "small": (10, 2, 50),
    "default": (30, 3, 1000),
    "medium": (70, 2, 70),
    "deep": (150, 3, 150),
    "dynamic": (150, 4, 200),
    "wide": (200, 4, 200),
}
SIZES = (5, 10, 20, 50)
TRIALS = ("trial06", "trial64")


def settings(base: SearchSettings, trial: str, policy: str) -> SearchSettings:
    minimum, multiplier, cap = POLICIES[policy]
    with (ROOT / "reports/pareto35.csv").open(encoding="utf8") as file:
        row = next(r for r in csv.DictReader(file) if r["name"] == trial)
    return SearchSettings(
        **(
            base.model_dump()
            | dict(
                query_preparer=True,
                genre_preferences=True,
                exclusions=True,
                movie_titles=True,
                rerank=True,
                min_candidates=minimum,
                candidate_multiplier=multiplier,
                max_candidates=cap,
            )
            | {k + "_weight": float(row[k]) for k in WEIGHTS}
        )
    )


def cases() -> list[dict]:
    from profile_dev import read_cases

    rows = read_cases()
    if len(rows) != 30 or len({r["query_id"] for r in rows if r["split"] == "dev"}) != 30:
        raise ValueError("Expected 30 distinct dev queries")
    return rows


def collect(policy_name: str | None = None) -> None:
    import psutil

    process = psutil.Process()
    process.cpu_affinity([process.cpu_affinity()[0]])
    import torch

    torch.set_num_threads(1)
    from movie_rag.diagnostics import Diagnostics
    from movie_rag.main import QdrantClient, build_handler, load_config, read_manifest

    config = load_config(RAG / "config.baseline.toml")
    path = config.index.state_dir / "manifest.json"
    manifest = read_manifest(path)
    if (
        config.llm.enabled
        or not config.transformer.local_only
        or config.qdrant.url != "http://127.0.0.1:6333"
        or manifest["catalog"]["movie_count"] != 75000
    ):
        raise ValueError("Expected local 75k baseline")
    OUT.mkdir(exist_ok=True)
    client = QdrantClient(url=config.qdrant.url, timeout=10)
    try:
        for trial in TRIALS:
            search = settings(config.search, trial, "default")
            handler = build_handler(config.model_copy(update={"search": search}), path, client)
            rec = handler._recommender
            for size in SIZES:
                for policy in [policy_name] if policy_name else POLICIES:
                    rec._settings = settings(config.search, trial, policy)
                    rows = []
                    for row in cases():
                        diag = Diagnostics()
                        query = replace(request(row["query"], Filters(**row["filters"])), limit=size)
                        resp = rec.recommend(query, diagnostics=diag)
                        if diag.llm_calls or diag.ranking is None:
                            raise ValueError("Expected weighted retrieval only")
                        trace = {c.movie_id: c for c in diag.ranking.pool}
                        items = [card(i.movie) for i in resp.items]
                        signals = []
                        for movie in items:
                            c = trace[movie["movie_id"]]
                            signals.append(
                                dict(
                                    genre=c.features["genre"] if diag.ranking.genre_groups else None,
                                    penalty=c.features["exclusion"],
                                    both=bool(c.bm25_rank and c.e5_rank),
                                )
                            )
                        rows.append(
                            dict(
                                query_id=row["query_id"],
                                query=query.query,
                                filters={k: v for k, v in asdict(query.filters).items() if v is not None},
                                requested_strategy="hybrid",
                                requested_k=size,
                                generate_explanations=False,
                                status="OK",
                                mode=resp.mode,
                                strategy_used=resp.strategy_used,
                                items=items,
                                warnings=[w.code for w in resp.warnings],
                                signals=signals,
                                depth=diag.requested_candidate_limit,
                            )
                        )
                    dest = OUT / f"depth36-{trial}-{policy}-{size}.json"
                    dest.write_text(
                        json.dumps(
                            dict(
                                search=rec._settings.model_dump(),
                                index_id=manifest["index_id"],
                                catalog=manifest["catalog"],
                                requests=rows,
                            ),
                            ensure_ascii=False,
                        ),
                        encoding="utf8",
                    )
                    print(dest.name, flush=True)
            del handler, rec
    finally:
        client.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--policy", choices=POLICIES)
    collect(parser.parse_args().policy)
