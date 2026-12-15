"""Live, retrieval-only ablations on the pinned 30 dev queries."""

import argparse
from dataclasses import asdict

from depth_dev import OUT, RAG, Filters, SearchSettings, card, cases, request
from judge_rankings import write_json
from profile_dev import DEV_SHA

from movie_rag.config import load_config  # isort: skip

INDEX = "3146c16fd38e1faa91d5b8ea2af8a72f4490ce6f1872137e3493f562aef6b511"
DATASET = "1359b425933ee5c6ad36ff8208feff59eb80269ca9c566188708070783b90e22"
CHANGES = {
    "full": {},
    "dynamic": {"min_candidates": 150},
    "no_preparation": {"query_preparer": False},
    "no_genres": {"genre_preferences": False},
    "no_negation": {"exclusions": False},
    "no_examples": {"movie_titles": False},
    "equal_rrf": {"rrf_bm25_weight": 1.0},
    "no_rerank": {"rerank": False},
    "no_quality": {"quality_weight": 0.0},
    "no_popularity": {"popularity_weight": 0.0},
    "no_mood": {"mood_weight": 0.0},
    "raw_mood": {"mood_standardize": False},
}
NAMES = (*CHANGES, "baseline")


def variant(name: str) -> SearchSettings:
    if name == "baseline":
        return load_config(RAG / "config.baseline.toml").search
    full = load_config(RAG / "config.depth36.toml").search
    return SearchSettings(**(full.model_dump() | CHANGES[name]))


def collect(names: list[str]) -> None:
    import psutil
    import torch
    from movie_rag.diagnostics import Diagnostics
    from movie_rag.main import QdrantClient, build_handler, read_manifest

    process = psutil.Process()
    process.cpu_affinity([process.cpu_affinity()[0]])
    torch.set_num_threads(1)
    base = load_config(RAG / "config.baseline.toml")
    path = base.index.state_dir / "manifest.json"
    manifest = read_manifest(path)
    if (
        base.llm.enabled
        or not base.transformer.local_only
        or base.qdrant.url != "http://127.0.0.1:6333"
        or manifest["index_id"] != INDEX
        or manifest["dataset_sha256"] != DATASET
    ):
        raise ValueError("Expected local #36 index without generation")
    client = QdrantClient(url=base.qdrant.url, timeout=10)
    try:
        for name in names:
            search = variant(name)
            handler = build_handler(base.model_copy(update={"search": search}), path, client)
            rows = []
            for q in cases():
                diag = Diagnostics()
                query = request(q["query"], Filters(**q["filters"]))
                resp = handler._recommender.recommend(query, diagnostics=diag)
                warnings = [w.code for w in resp.warnings]
                if diag.llm_calls or "RETRIEVAL_DEGRADED" in warnings or search.rerank != (diag.ranking is not None):
                    raise ValueError(f"Unexpected pipeline for {name} {q['query_id']}")
                rows.append(
                    dict(
                        query_id=q["query_id"],
                        query=query.query,
                        filters={k: v for k, v in asdict(query.filters).items() if v is not None},
                        requested_strategy="hybrid",
                        requested_k=5,
                        generate_explanations=False,
                        status="OK",
                        mode=resp.mode,
                        strategy_used=resp.strategy_used,
                        items=[card(i.movie) for i in resp.items],
                        warnings=warnings,
                        depth=diag.requested_candidate_limit,
                    )
                )
            write_json(
                OUT / f"dev37-{name}.json",
                dict(
                    search=search.model_dump(),
                    index_id=INDEX,
                    dev_sha256=DEV_SHA,
                    dataset_sha256=manifest["dataset_sha256"],
                    catalog=manifest["catalog"],
                    requests=rows,
                ),
            )
            print(name, flush=True)
            del handler
    finally:
        client.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--name", choices=NAMES)
    args = parser.parse_args()
    collect([args.name] if args.name else list(NAMES))
