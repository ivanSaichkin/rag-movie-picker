"""Windows guest benchmark with an ephemeral loopback gRPC server and Gin handler."""

import argparse
import json
import os
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from threading import Event

import grpc
import psutil
from movie_rag.main import QdrantClient, build_handler, load_config, rpc

from ablation_dev import NAMES, variant
from depth_dev import OUT, POLICIES, RAG, SIZES, TRIALS, cases, settings
from profile_dev import SERVICES, mib, read_cases

CONTAINERS = SERVICES[1:]


def containers(stop: Event, samples: list) -> None:
    while not stop.is_set():
        raw = subprocess.check_output(
            ["docker", "stats", "--no-stream", "--format", "{{.Name}} {{.MemUsage}}", *CONTAINERS], timeout=20
        )
        usage = {name: mib(value) for name, value in (line.split(" ", 1) for line in raw.decode().splitlines())}
        if set(usage) != set(CONTAINERS):
            raise RuntimeError("Incomplete Docker sample")
        samples.append((time.monotonic(), usage))


def benchmark(trial: str, policy_name: str | None = None, *, ablation: bool = False) -> None:
    process = psutil.Process()
    if trial not in ("native", "idle"):
        process.cpu_affinity([process.cpu_affinity()[0]])
    import torch

    if trial not in ("native", "idle"):
        torch.set_num_threads(1)
    config = load_config(RAG / "config.baseline.toml")
    if config.llm.enabled or not config.transformer.local_only or config.qdrant.url != "http://127.0.0.1:6333":
        raise ValueError("Expected local-only baseline")
    base = config.search
    if ablation:
        config = config.model_copy(update={"search": variant(trial)})
    elif trial in TRIALS:
        config = config.model_copy(update={"search": settings(base, trial, "default")})
    queries = cases() if ablation else read_cases()
    with ExitStack() as stack:
        client = QdrantClient(url=config.qdrant.url, timeout=10)
        stack.callback(client.close)
        handler = build_handler(config, config.index.state_dir / "manifest.json", client)
        pipeline = handler._recommender._retrieval_pipeline
        stages = {}

        def timer(func, name):
            def timed(*args, **kwargs):
                start = time.perf_counter()
                result = func(*args, **kwargs)
                stages[name] = stages.get(name, 0) + (time.perf_counter() - start) * 1000
                return result

            return timed

        pipeline._dense_encoder.encode_query = timer(pipeline._dense_encoder.encode_query, "encode")
        for name in ("search_dense", "search_sparse", "search_similar"):
            setattr(pipeline._store, name, timer(getattr(pipeline._store, name), "store"))
        workers = stack.enter_context(ThreadPoolExecutor(max_workers=2))
        server = grpc.server(workers)
        rpc.add_RagServiceServicer_to_server(handler, server)
        port = server.add_insecure_port("127.0.0.1:0")
        server.start()
        stack.callback(lambda: server.stop(0).wait())
        go = stack.enter_context(
            subprocess.Popen(
                [OUT / "depthbench.exe", str(port)],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                env={**os.environ, "GOMAXPROCS": "1"},
            )
        )
        child = psutil.Process(go.pid)
        child.cpu_affinity(process.cpu_affinity())
        samples = []
        stop = Event()
        monitor = workers.submit(containers, stop, samples)
        stack.callback(stop.set)

        def send(q: dict, k: int) -> dict:
            stages.clear()
            payload = dict(
                query=q["query"], filters=q["filters"], limit=k, strategy="hybrid", disable_llm=True, generate_explanations=False
            )
            go.stdin.write(json.dumps(payload).encode() + b"\n")
            go.stdin.flush()
            response = json.loads(go.stdout.readline())
            body = response["Body"]
            if response["Status"] != 200:
                raise RuntimeError((response["Status"], q["query_id"], body.get("code")))
            return dict(
                status=response["Status"],
                ids=[r["movie_id"] for r in body["items"]],
                ms=response["Milliseconds"],
                strategy=body["strategy_used"],
                warnings=[w["code"] for w in body.get("warnings") or []],
                stages=stages.copy(),
            )

        for q in queries[:3]:
            send(q, 5)
        while not samples:
            if monitor.done():
                monitor.result()
            time.sleep(0.05)
        output = dict(threads=torch.get_num_threads(), cpu=process.cpu_affinity(), runs={})
        policies = [policy_name] if policy_name else list(POLICIES)
        for policy in policies if trial in TRIALS else ["default"]:
            if trial in TRIALS:
                handler._recommender._settings = settings(base, trial, policy)
            for size in [5] if ablation or trial in ("native", "idle") else SIZES:
                rows = []
                sequence = [q for q in queries[:12] for _ in range(2)] if trial == "idle" else queries * 2
                for index, q in enumerate(sequence):
                    if trial == "idle" and index % 2 == 0:
                        time.sleep(6.2)
                    result = send(q, size)
                    stamp, usage = samples[-1]
                    rows.append(
                        dict(
                            **result,
                            memory=dict(**usage, python=process.memory_info().rss / 2**20, go=child.memory_info().rss / 2**20),
                            age=time.monotonic() - stamp,
                            sample=len(samples),
                        )
                    )
                output["runs"][f"{policy}-{size}"] = rows
                print(
                    trial,
                    policy,
                    size,
                    round(max(x["ms"] for x in rows), 1) if trial == "idle" else round(sorted(x["ms"] for x in rows)[56], 1),
                    flush=True,
                )
        stop.set()
        monitor.result()
        for key, rows in output["runs"].items():
            path = OUT / (f"cost37-{trial}.json" if ablation else f"cost36-{trial}-{key}.json")
            data = dict(threads=output["threads"], cpu=output["cpu"], rows=rows)
            if ablation:
                data["search"] = config.search.model_dump()
            path.write_text(json.dumps(data), encoding="utf8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trial", nargs="?", choices=["native", "idle", "baseline", *TRIALS])
    parser.add_argument("--ablation", choices=NAMES)
    parser.add_argument("--policy", choices=POLICIES)
    args = parser.parse_args()
    if bool(args.trial) == bool(args.ablation) or (args.policy and args.ablation):
        parser.error("Choose either trial [--policy ...] or --ablation NAME")
    benchmark(args.ablation or args.trial, args.policy, ablation=bool(args.ablation))
