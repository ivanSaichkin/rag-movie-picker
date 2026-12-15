"""Frozen #41 holdout. Only the disposable local Qdrant copy is queried."""

import argparse
import hashlib
import json
import os
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from pathlib import Path

import grpc
import psutil
import torch
from movie_rag.adapters.grpc_handler import RagHandler
from movie_rag.main import QdrantClient, build_handler, load_config, read_manifest, rpc

from ablation_dev import DATASET, INDEX, OUT, RAG
from judge_rankings import ROOT, RecommenderClient, collect, write_json
from movie_eval.judge import digest

HOLDOUT = ROOT / "goldenset/split_50/holdout.jsonl"
SEARCH = {
    "baseline": "a029a15888ef70a6aed4f8b0eb39ebe9830b0853c2c422f3e25dcf68483f7300",
    "ablation37": "de9209382b17868995c124df8a38eb4e392aecbe553021f2bb7fd28b58507a06",
}


def verify(path: Path, expected: str) -> None:
    if hashlib.sha256(path.read_bytes()).hexdigest() != expected:
        raise ValueError(f"Unexpected input: {path}")


@contextmanager
def serve(name: str) -> Iterator[tuple[int, RagHandler]]:
    settings = load_config(RAG / f"config.{name}.toml")
    path = settings.index.state_dir / "manifest.json"
    manifest = read_manifest(path)
    if (
        settings.llm.enabled
        or not settings.transformer.local_only
        or manifest["index_id"] != INDEX
        or manifest["dataset_sha256"] != DATASET
        or digest(settings.search.model_dump()) != SEARCH[name]
    ):
        raise ValueError("Expected frozen #37 settings and local index")
    verify(HOLDOUT, "05af525ecbfcd670cc92de0fc089f26a23329d11fe4b14fd602a1354d53ebe2d")
    verify(path.parent / "mood-v1.npz", "f400a309299f51d62bb06ff908976ee6115667463a08665632fcb93020a98755")
    with closing(QdrantClient(url="http://127.0.0.1:16441", timeout=10)) as client, ThreadPoolExecutor(2) as workers:
        handler = build_handler(settings, path, client)
        server = grpc.server(workers)
        rpc.add_RagServiceServicer_to_server(handler, server)
        port = server.add_insecure_port("127.0.0.1:0")
        server.start()
        try:
            yield port, handler
        finally:
            server.stop(0).wait()


def capture(name: str, port: int) -> None:
    with closing(RecommenderClient(f"127.0.0.1:{port}", 30)) as client:
        data = collect(client, HOLDOUT, "hybrid", 20, 0)
    if data["catalog"]["movie_count"] != 75000:
        raise ValueError("Incomplete catalog")
    for row in data["requests"]:
        del row["latency_ms"]
    target = OUT / f"holdout41-{name}.json"
    if target.exists() and json.loads(target.read_text(encoding="utf8")) != data:
        raise ValueError("Snapshot changed")
    write_json(target, data)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("name", choices=SEARCH)
    parser.add_argument("--profile", action="store_true")
    args = parser.parse_args()
    os.environ.pop("MOVIE_RAG_IMPRESSIONS_PATH", None)
    process = psutil.Process()
    process.cpu_affinity([process.cpu_affinity()[0]])
    torch.set_num_threads(1)
    with serve(args.name) as (port, handler):
        if args.profile:
            from profile41 import benchmark

            benchmark(args.name, port, handler)
        else:
            capture(args.name, port)
