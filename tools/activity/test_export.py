import json
import os
from pathlib import Path
from uuid import uuid4

import duckdb
import pytest
from export import EVENTS, SHOWS, export


def test_midnight_and_replay(tmp_path):
    user, key, other = (str(uuid4()) for _ in range(3))
    events = tmp_path / "events.csv"
    journal = tmp_path / "shows"
    output = tmp_path / "out"
    events.write_text(
        "user_id,request_id,action_index,occurred_at,movie_id,recommendation_id,action,old_status,old_liked,new_status,new_liked\n"
        f"{user},{uuid4()},1,2026-05-02 03:00:00+03,603,{key},like,watched,,watched,t\n"
        f"{user},{uuid4()},1,2026-05-02 00:01:00+00,603,{key},change_rating,watched,t,watched,f\n"
        f"{user},{uuid4()},1,2026-05-02 00:02:00+00,603,,remove,watched,f,,\n"
    )
    row = {
        "timestamp": "2026-05-01T23:59:59Z",
        "movie_id": 603,
        "recommendation_id": key,
        "position": 1,
        "features": {"a": 0.2},
    }
    journal.write_text(
        "\n".join(
            json.dumps(item)
            for item in (
                row,
                row,
                dict(row, movie_id=604),
                dict(row, recommendation_id=other),
            )
        )
    )
    for _ in range(2):
        export(events, [journal], output)
        with duckdb.connect() as db:
            a = db.read_parquet(str(output / "2026-05-01.parquet"))
            assert a.count("*").fetchall()[0] == (4,)
            assert a.filter("action is null").count("*").fetchall()[0] == (2,)
            assert a.filter("action is not null").project(
                "action,new_liked,features"
            ).fetchall() == [
                ("like", True, '{"a":0.2}'),
                ("change_rating", False, '{"a":0.2}'),
            ]
            b = db.read_parquet(str(output / "2026-05-02.parquet"))
            assert b.project("action,impression").fetchall() == [("remove", None)]


@pytest.mark.skipif(
    not os.getenv("SYNTHETIC_ACTIVITY_CSV"), reason="requires browser fixture"
)
def test_browser_snapshot(tmp_path):
    events = Path(os.environ["SYNTHETIC_ACTIVITY_CSV"])
    journal = events.with_name("shows.jsonl")
    export(events, [journal, journal.with_suffix(".jsonl.1")], tmp_path)
    with duckdb.connect() as db:
        rows = db.read_parquet(str(tmp_path / "*.parquet"))
        db.execute(EVENTS, [str(events)])
        db.execute(SHOWS, [[str(journal), str(journal.with_suffix(".jsonl.1"))]])
        rows.create_view("result")
        assert (
            db.execute("""SELECT * FROM events EXCEPT ALL
            SELECT user_id,request_id,action_index,occurred_at,movie_id,recommendation_id,
            action,old_status,old_liked,new_status,new_liked FROM result WHERE action IS NOT NULL""").fetchall()
            == []
        )
        assert (
            db.execute(
                """SELECT impression FROM shows EXCEPT SELECT impression FROM result"""
            ).fetchall()
            == []
        )
        assert rows.count("*").fetchall()[0] == (16,)
        assert rows.filter("action is null and movie_id=604").count("*").fetchall()[
            0
        ] == (2,)
        assert rows.filter("shown_at is null and recommendation_id is null").count(
            "*"
        ).fetchall()[0] == (7,)
        assert rows.filter("shown_at is not null and movie_id=603").count(
            "*"
        ).fetchall()[0] == (7,)
        assert rows.filter("action='change_rating'").project(
            "old_liked,new_liked"
        ).fetchall()[0] == (True, False)
