"""Run the first ten real requests through the same guest HTTP API as the browser."""

import argparse
import json
from itertools import islice
from pathlib import Path
from time import perf_counter
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent
QUERIES = ROOT / "goldenset/real_requests_ru/queries.jsonl"


def run(base_url: str, output: Path) -> None:
    guest = base_url.rstrip("/") + "/api/v1/guest"
    with urlopen(guest + "/catalog", timeout=30) as response:
        catalog = json.load(response)
    if catalog["movie_count"] != 75000 or "hybrid" not in catalog["available_strategies"]:
        raise ValueError("Expected the hybrid 75k catalog")
    with QUERIES.open(encoding="utf-8") as stream:
        cases = [json.loads(line) for line in islice(stream, 10)]
    if len(cases) != 10:
        raise ValueError("Expected ten real requests")

    results = []
    for case in cases:
        body = {
            "query": case["query"],
            "filters": case["filters"],
            "strategy": "hybrid",
            "limit": 3,
            "disable_llm": True,
            "generate_explanations": False,
        }
        request = Request(
            guest + "/recommendations",
            data=json.dumps(body, ensure_ascii=False).encode(),
            headers={"Content-Type": "application/json", "Origin": base_url.rstrip("/")},
        )
        start = perf_counter()
        with urlopen(request, timeout=35) as response:
            answer = json.load(response)
        elapsed = round((perf_counter() - start) * 1000, 1)
        items = answer["items"]
        ids = [movie["movie_id"] for movie in items]
        if answer["mode"] not in {"retrieval_only", "empty"} or answer["strategy_used"] != "hybrid":
            raise ValueError(f"Unexpected ranking mode for {case['query_id']}")
        if len(ids) != len(set(ids)) or len(ids) > 3:
            raise ValueError(f"Duplicate or extra cards for {case['query_id']}")
        results.append({"query_id": case["query_id"], "latency_ms": elapsed, "request": body, "response": answer})
        print(case["query_id"], elapsed, ids, flush=True)

    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps({"catalog": catalog, "results": results}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:8080")
    parser.add_argument("--output", type=Path, default=ROOT / "results/guest-75k.json")
    args = parser.parse_args()
    run(args.base_url, args.output)
