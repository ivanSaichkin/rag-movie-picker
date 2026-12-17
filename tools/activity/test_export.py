import json
import os
from pathlib import Path
from uuid import uuid4

import duckdb
import pytest
from export import EVENTS, SHOWS, export


def test_join_guest_and_owner_by_recommendation_id(tmp_path):
    user, guest, owner, empty = (str(uuid4()) for _ in range(4))
    events = tmp_path / "events.csv"
    shows = tmp_path / "shows.jsonl"
    searches = tmp_path / "searches.csv"
    output = tmp_path / "out"
    at = "2026-12-17T10:00:00Z"
    events.write_text(
        "user_id,request_id,action_index,occurred_at,movie_id,recommendation_id,action,old_status,old_liked,new_status,new_liked\n"
        f"{user},{uuid4()},1,{at},603,{owner},like,watched,,watched,t\n"
    )
    shows.write_text(
        "\n".join(
            json.dumps(
                {
                    "timestamp": at,
                    "recommendation_id": key,
                    "movie_id": 603,
                    "position": 1,
                }
            )
            for key in [owner, guest]
        )
    )
    searches.write_text(
        "recommendation_id,request_id,user_id,created_at,source,query,status\n"
        f'{guest},same,,{at},guest,"космос, время",ok\n'
        f"{owner},same,{user},{at},authenticated,фантастика,ok\n"
        f"{empty},same,,{at},guest,пусто,ok\n",
        encoding="utf-8",
    )
    export(events, [shows], output, searches=searches)
    with duckdb.connect() as db:
        rows = db.read_parquet(str(output / "*.parquet"))
        assert rows.count("*").fetchall()[0] == (3,)
        assert rows.filter("search_source='guest' AND movie_id=603").project(
            "query, search_user_id, action"
        ).fetchall()[0] == ("космос, время", None, None)
        assert rows.filter("action='like'").project(
            "query, search_user_id::VARCHAR"
        ).fetchall()[0] == ("фантастика", user)
        assert rows.filter("movie_id IS NULL").project("query").fetchall()[0] == (
            "пусто",
        )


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
