"""Warm guest latency from Gin entry through response serialization, Windows."""

import json
import math
import os
import subprocess
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory

import psutil
from movie_rag.adapters.grpc_handler import RagHandler
from movie_rag.adapters.impressions import ImpressionJournal

from judge_rankings import write_json
from profile_dev import mib

OUT = Path(__file__).resolve().parent / "results"


def benchmark(name: str, port: int, handler: RagHandler) -> None:
    snapshot = json.loads((OUT / f"holdout41-{name}.json").read_text(encoding="utf8"))
    queries = snapshot["requests"]
    process = psutil.Process()
    with (
        TemporaryDirectory() as temp,
        subprocess.Popen(
            [OUT / "depthbench.exe", str(port)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            env={**os.environ, "GOMAXPROCS": "1"},
        ) as go,
    ):
        child = psutil.Process(go.pid)
        child.cpu_affinity(process.cpu_affinity())
        path = Path(temp) / "shows.jsonl"
        journal = ImpressionJournal(path)

        def send(query: dict) -> dict:
            payload = dict(
                query=query["query"],
                filters=query["filters"],
                limit=5,
                strategy="hybrid",
                disable_llm=True,
                generate_explanations=False,
            )
            go.stdin.write(json.dumps(payload).encode() + b"\n")
            go.stdin.flush()
            sample = json.loads(go.stdout.readline())
            body = sample["Body"]
            ids = [m["movie_id"] for m in body.get("items") or []]
            return dict(
                id=query["query_id"],
                status=sample["Status"],
                ms=sample["Milliseconds"],
                n=len(ids),
                strategy=body.get("strategy_used"),
                same=ids == [m["movie_id"] for m in query["items"]],
                rss=[p.memory_info().rss / 2**20 for p in (process, child)],
            )

        for row in queries:
            send(row)
        results = {"off": [], "on": []}
        memory = []
        # Alternate which condition runs first to limit drift.
        for repeat in range(5):
            for i, row in enumerate(queries):
                for flag in (0, 1) if (i + repeat) % 2 == 0 else (1, 0):
                    handler._journal = journal if flag else None
                    results["on" if flag else "off"].append(send(row))
                if i in (9, 19):
                    stats = subprocess.check_output(
                        ["docker", "stats", "--no-stream", "--format", "{{.Name}} {{.MemUsage}}", "holdout41", "pg41", "redis41"],
                        timeout=20,
                        text=True,
                    )
                    usage = {k: mib(v) for k, v in (line.split(" ", 1) for line in stats.splitlines())}
                    if len(usage) != 3:
                        raise ValueError("Incomplete Docker stats")
                    memory.append(dict(**usage, python=process.memory_info().rss / 2**20, go=child.memory_info().rss / 2**20))
        go.stdin.close()
        if go.wait(timeout=10):
            raise RuntimeError("Go benchmark failed")
        events = [json.loads(line) for line in path.read_text().splitlines()]
        if len(events) != sum(row["n"] for row in results["on"]):
            raise ValueError("Missing impressions")
        write_json(
            OUT / f"timings41-{name}.json", dict(results=results, memory=memory, events=len(events), bytes=path.stat().st_size)
        )
        for key, rows in results.items():
            ms = sorted(row["ms"] for row in rows)
            print(name, key, median(ms), ms[math.ceil(0.95 * len(ms)) - 1], max(ms), sum(not row["same"] for row in rows))
        print(max(memory, key=lambda sample: sum(sample.values())))
