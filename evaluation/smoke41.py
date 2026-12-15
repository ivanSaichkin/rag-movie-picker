"""Exercise the isolated Go API and RAG with synthetic actions only."""

import json
import os
import secrets
import subprocess
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

import httpx
from movie_rag.adapters.grpc_handler import RagHandler

from holdout41 import OUT, serve

ORIGIN = "http://127.0.0.1:18041"


def exercise(client: httpx.Client, handler: RagHandler, journal: Path) -> None:
    pipeline = handler._recommender._retrieval_pipeline
    titles = pipeline._movie_titles
    snapshot = json.loads((OUT / "holdout41-ablation37.json").read_text(encoding="utf8"))
    for q in snapshot["requests"]:
        excluded = titles.extract(q["query"]).excluded
        ids = [item["movie_id"] for item in q["items"]]
        print(q["query_id"], sorted(excluded), ids)
        assert len(ids) == len(set(ids)) and not excluded.intersection(ids)

    payload = dict(
        query="Фильмы как Матрица 1999",
        limit=5,
        strategy="hybrid",
        disable_llm=True,
        generate_explanations=False,
        filters=dict(genre_ids=[878], year_from=1990, year_to=2020, min_rating=6),
    )
    assert 603 in titles.extract(payload["query"]).excluded
    guest = client.post("guest/recommendations", json=payload).raise_for_status().json()
    assert guest["history_id"] is None and guest["mode"] == "retrieval_only"
    account = dict(email=f"{uuid4()}@example.invalid", password=secrets.token_hex(18))
    token = client.post("auth/register", json=account).raise_for_status().json()["access_token"]
    client.headers["Authorization"] = "Bearer " + token
    assert client.get("history").raise_for_status().json()["total"] == 0
    saved = client.post("recommendations", json=payload).raise_for_status().json()
    rid = saved["recommendation_id"]
    assert saved["items"] == guest["items"] and guest["recommendation_id"] != rid
    ids = [item["movie_id"] for item in saved["items"]]
    assert len(set(ids)) == len(ids) == 5 and 603 not in ids
    for item in saved["items"]:
        assert 1990 <= item["year"] <= 2020 and item["rating"] >= 6 and 878 in [g["id"] for g in item["genres"]]
    history = client.get("history/" + saved["history_id"]).raise_for_status().json()["response"]
    assert history["items"] == saved["items"] and history["recommendation_id"] == rid
    event = dict(movie_id=ids[0], event_id=str(uuid4()), action="card_open", recommendation_id=rid)
    for _ in range(2):
        assert client.post("movie-events", json=event).status_code == 204
    client.put(
        f"my/movies/{ids[0]}",
        json={"status": "watched", "liked": True},
        headers={"X-Recommendation-ID": rid, "Idempotency-Key": str(uuid4())},
    ).raise_for_status()
    for method, strategy in [("search_dense", "bm25"), ("search_sparse", "transformer")]:
        with patch.object(pipeline._store, method, side_effect=OSError("test outage")):
            result = (
                client.post("guest/recommendations", json=payload | {"query": "Космические путешествия"})
                .raise_for_status()
                .json()
            )
            assert result["strategy_used"] == strategy and "RETRIEVAL_DEGRADED" in [w["code"] for w in result["warnings"]]
            assert result["items"]
    rows = [json.loads(line) for line in journal.read_text().splitlines()]
    for key in (rid, guest["recommendation_id"]):
        assert [(r["position"], r["movie_id"]) for r in rows if r["recommendation_id"] == key] == list(enumerate(ids, 1))
    assert client.get("history").raise_for_status().json()["total"] == 1
    print("HTTP, history, events, fallback OK", ids, len(rows))


def main() -> None:
    db = "test" + uuid4().hex
    subprocess.run(["docker", "exec", "pg41", "createdb", "-U", "postgres", db], check=True)
    with TemporaryDirectory() as tmp:
        folder = Path(tmp)
        journal = folder / "shows.jsonl"
        os.environ["MOVIE_RAG_IMPRESSIONS_PATH"] = str(journal)
        with serve("ablation37") as (port, handler):
            env = dict(
                SystemRoot=os.environ["SystemRoot"],
                HTTP_ADDR=ORIGIN.split("//")[1],
                ALLOWED_ORIGIN=ORIGIN,
                DATABASE_URL=f"postgres://postgres:holdout41@127.0.0.1:15441/{db}?sslmode=disable",
                JWT_SECRET=secrets.token_hex(32),
                REGISTRATION_ENABLED="true",
                REDIS_ADDR="127.0.0.1:16341",
                RAG_GRPC_ADDR=f"127.0.0.1:{port}",
                LOG_LEVEL="error",
            )
            subprocess.run([OUT / "migrate.exe", "up"], env=env, check=True)
            with (
                subprocess.Popen([OUT / "api.exe"], env=env) as api,
                httpx.Client(base_url=ORIGIN + "/api/v1/", headers={"Origin": ORIGIN}, trust_env=False, timeout=30) as client,
            ):
                try:
                    for _ in range(60):
                        if api.poll() is not None:
                            raise RuntimeError("API stopped")
                        try:
                            if client.get(ORIGIN + "/ready").is_success:
                                break
                        except httpx.ConnectError:
                            pass
                        time.sleep(0.2)
                    else:
                        raise TimeoutError("API readiness")
                    exercise(client, handler, journal)
                finally:
                    api.terminate()
        csv = folder / "events.csv"
        csv.write_bytes(
            subprocess.check_output(
                [
                    "docker",
                    "exec",
                    "pg41",
                    "psql",
                    "-U",
                    "postgres",
                    "-d",
                    db,
                    "-c",
                    "COPY (SELECT * FROM movie_activity) TO STDOUT WITH CSV HEADER",
                ]
            )
        )
        uv = ["uv", "run", "--offline", "--no-project", "--with", "duckdb==2.0.1", "python"]
        subprocess.run([*uv, OUT.parents[1] / "tools/activity/export.py", csv, folder / "out", journal], check=True)
        subprocess.run(
            [
                *uv,
                "-c",
                """
import duckdb,sys
r = duckdb.read_parquet(sys.argv[1])
assert r.filter("action is null").count("*").fetchall()[0][0]==19
assert sorted(r.filter("position=1 and features is not null and action is not null").select("action").fetchall()) == [
    ('card_open',),('like',),('watched',)]
assert r.count("*").fetchall()[0][0]==22
print("Parquet OK")
""",
                folder / "out/*.parquet",
            ],
            check=True,
        )


if __name__ == "__main__":
    main()
