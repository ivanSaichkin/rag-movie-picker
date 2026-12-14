"""Profile the local Windows + Docker Desktop guest stack on split_50/dev v1."""

import argparse
import hashlib
import json
import math
import subprocess
import time
import tomllib
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from threading import Event
from urllib.request import Request, urlopen

from judge_rankings import ROOT, build_pool, write_json
from movie_eval.judge import K, digest

DEV = ROOT / "goldenset/split_50/dev.jsonl"
DEV_SHA = "ca83f1655bf9f63bcbb4419d263e41a2c23d1dffe43daba543b297b58f0cff32"
ORIGIN = "http://127.0.0.1:8080"
ROUTE = "/api/v1/guest/recommendations"
API = "rag-movie-picker-backend-api-1"
SERVICES = [API, "movie-picker-qdrant", "rag-movie-picker-backend-postgres-1", "rag-movie-picker-backend-redis-1"]
INTERVAL = 6.2
REPEATS = 2
WARMUP = 3


def read_cases() -> list[dict]:
    raw = DEV.read_text(encoding="utf-8")
    if hashlib.sha256(raw.encode()).hexdigest() != DEV_SHA:
        raise ValueError("Expected approved dev v1")
    return [json.loads(line) for line in raw.splitlines()]


def post(case: dict) -> dict:
    body = dict(
        query=case["query"], filters=case["filters"], strategy="hybrid", limit=K, disable_llm=True, generate_explanations=False
    )
    rid = str(uuid.uuid4())
    headers = {"Content-Type": "application/json", "Origin": ORIGIN, "X-Request-ID": rid}
    with urlopen(Request(ORIGIN + ROUTE, json.dumps(body).encode(), headers), timeout=35) as response:
        answer = json.load(response)
        if response.headers["X-Request-ID"] != rid:
            raise ValueError("Request ID mismatch")
    if answer["mode"] not in {"retrieval_only", "empty"} or answer["strategy_used"] not in {"hybrid", "bm25", "transformer"}:
        raise ValueError("Unexpected mode or strategy")
    ids = [item["movie_id"] for item in answer["items"]]
    if len(ids) > K or len(set(ids)) != len(ids):
        raise ValueError("Invalid movie IDs")
    return dict(request_id=rid, query_id=case["query_id"], ids=ids, strategy=answer["strategy_used"], mode=answer["mode"])


def mib(usage: str) -> float:
    value = usage.split("/")[0].strip()
    for suffix, scale in (("GiB", 1024), ("MiB", 1), ("KiB", 1 / 1024), ("B", 1 / 1024**2)):
        if value.endswith(suffix):
            return float(value.removesuffix(suffix)) * scale
    raise ValueError(usage)


def sample_memory(stop: Event, pid: int) -> list[dict]:
    samples = []
    while not stop.is_set():
        output = subprocess.check_output(["docker", "stats", "--no-stream", "--format", "{{.Name}} {{.MemUsage}}", *SERVICES])
        usage = {name: mib(value) for name, value in (line.split(" ", 1) for line in output.decode().splitlines())}
        if set(usage) != set(SERVICES):
            raise ValueError("Missing container stats")
        usage["python"] = (
            int(subprocess.check_output(["pwsh", "-NoProfile", "-Command", f"(Get-Process -Id {pid}).WorkingSet64"])) / 2**20
        )
        samples.append({"time": time.time(), "mib": usage})
    return samples


def attach_times(rows: list[dict], logs: str) -> None:
    pending = {row["request_id"]: row for row in rows}
    for line in logs.splitlines():
        if not line.startswith("{"):
            continue
        event = json.loads(line)
        rid = event.get("request_id")
        if rid in pending and event.get("path") == ROUTE and event["status"] == 200:
            pending.pop(rid)["go_ms"] = event["duration_ms"]
    if pending:
        raise ValueError(f"Missing Go timings for {len(pending)} requests")


def summarize(rows: list[dict], samples: list[dict]) -> dict:
    times = sorted(row["go_ms"] for row in rows)
    return {
        "requests": len(rows),
        "go_p95_ms": times[math.ceil(0.95 * len(times)) - 1],
        "short": sum(len(row["ids"]) < K for row in rows),
        "single_branch": sum(row["strategy"] != "hybrid" for row in rows),
        "sampled_peak_mib": max(sum(sample["mib"].values()) for sample in samples),
    }


def validate_snapshot(snapshot: dict, cases: list[dict]) -> None:
    build_pool({"dev": snapshot})
    if snapshot["catalog"]["movie_count"] != 75000:
        raise ValueError("Expected 75k")
    rows = snapshot["requests"]
    if [(r["query_id"], r["query"]) for r in rows] != [(c["query_id"], c["query"]) for c in cases]:
        raise ValueError("Snapshot differs from dev")
    if any(r["filters"] != {"genre_ids": []} or r["requested_strategy"] != "hybrid" for r in rows):
        raise ValueError("Expected unfiltered hybrid search")


def freeze(snapshot: dict, output: Path) -> None:
    service = ROOT.parent / "recommender"
    raw = (service / "config.toml").read_bytes()
    config = tomllib.loads(raw.decode())
    state = service / config["index"]["state_dir"]
    manifest = json.loads((state / "manifest.json").read_text(encoding="utf-8"))
    if manifest["status"] != "ready" or manifest["catalog"]["movie_count"] != 75000:
        raise ValueError("Expected a ready 75k index")
    if manifest["config"]["collection"] != config["qdrant"]["collection"]:
        raise ValueError("Collection mismatch")
    rows = snapshot["requests"]
    metadata = {
        "raw_snapshot": digest(snapshot),
        "dev_sha256": DEV_SHA,
        "checkout": subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip(),
        "local_config_sha256": hashlib.sha256(raw).hexdigest(),
        "search": config["search"],
        "index": {key: manifest[key] for key in ("version", "index_id", "dataset_sha256", "config")},
        "request": dict(strategy="hybrid", k=K, disable_llm=True, generate_explanations=False, concurrency=1, repeats=1),
        "short": sum(len(row["items"]) < K for row in rows),
        "single_branch": sum(row["strategy_used"] != "hybrid" for row in rows),
    }
    write_json(output, {**snapshot, "metadata": metadata})


def verify(snapshot: dict, profile: dict) -> dict:
    if profile["snapshot"] != digest(snapshot) or profile["dev_sha256"] != DEV_SHA:
        raise ValueError("Profile belongs to another snapshot or split")
    expected = snapshot["requests"] * REPEATS
    rows = profile["requests"]
    if [row["query_id"] for row in rows] != [row["query_id"] for row in expected]:
        raise ValueError("Incomplete or reordered load run")
    if len({row["request_id"] for row in rows}) != len(rows):
        raise ValueError("Duplicate request ID")
    summary = summarize(rows, profile["memory"])
    if summary != profile["summary"]:
        raise ValueError("Profile summary mismatch")
    different = sum(
        row["ids"] != [movie["movie_id"] for movie in request["items"]] for row, request in zip(rows, expected, strict=True)
    )
    return {**summary, "different_rankings": different}


def run(snapshot: dict, cases: list[dict], output: Path) -> None:
    with urlopen(ORIGIN + "/api/v1/guest/catalog", timeout=30) as response:
        if json.load(response)["movie_count"] != 75000:
            raise ValueError("Expected 75k")
    pid = int(
        subprocess.check_output(
            ["pwsh", "-NoProfile", "-Command", "(Get-NetTCPConnection -State Listen -LocalPort 50051).OwningProcess"]
        )
    )
    since = datetime.now(UTC).isoformat()
    warmup = []
    rows = []
    for case in cases[:WARMUP]:
        warmup.append(post(case))
        time.sleep(INTERVAL)
    stop = Event()
    with ThreadPoolExecutor(max_workers=1) as executor:
        memory = executor.submit(sample_memory, stop, pid)
        try:
            for i, case in enumerate(cases * REPEATS):
                if i:
                    time.sleep(INTERVAL)
                if memory.done():
                    memory.result()
                rows.append(post(case))
                print(len(rows), case["query_id"], flush=True)
        finally:
            stop.set()
        samples = memory.result()
    logs = subprocess.check_output(["docker", "logs", "--since", since, API], stderr=subprocess.STDOUT)
    attach_times(rows, logs.decode("utf-8"))
    result = {
        "snapshot": digest(snapshot),
        "dev_sha256": DEV_SHA,
        "start": since,
        "profile": dict(k=K, repeats=REPEATS, interval=INTERVAL, concurrency=1, disable_llm=True, strategy="hybrid"),
        "warmup": warmup,
        "requests": rows,
        "memory": samples,
        "summary": summarize(rows, samples),
    }
    write_json(output, result)
    print(verify(snapshot, result))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for command in ("freeze", "load", "verify"):
        sub = commands.add_parser(command)
        sub.add_argument("snapshot", type=Path)
        if command == "verify":
            sub.add_argument("profile", type=Path)
        else:
            sub.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.command != "verify" and args.out.exists():
        parser.error("Choose a new output file")
    data = json.loads(args.snapshot.read_text(encoding="utf-8"))
    dev = read_cases()
    validate_snapshot(data, dev)
    if args.command == "verify":
        print(verify(data, json.loads(args.profile.read_text(encoding="utf-8"))))
    elif args.command == "freeze":
        freeze(data, args.out)
    else:
        run(data, dev, args.out)
