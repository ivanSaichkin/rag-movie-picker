"""Join movie_activity CSV, impression journals and an optional search_events CSV."""

import argparse
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory

import duckdb

EVENTS = """
CREATE TABLE events AS
SELECT DISTINCT * FROM read_csv(?, header=true, auto_detect=false, columns={
'user_id':'UUID','request_id':'UUID','action_index':'BIGINT','occurred_at':'TIMESTAMPTZ',
'movie_id':'BIGINT','recommendation_id':'UUID','action':'VARCHAR','old_status':'VARCHAR',
'old_liked':'BOOLEAN','new_status':'VARCHAR','new_liked':'BOOLEAN'})
"""

SHOWS = """
CREATE TABLE shows AS
SELECT DISTINCT
    (json->>'recommendation_id')::UUID AS recommendation_id,
    (json->>'movie_id')::BIGINT AS movie_id,
    (json->>'timestamp')::TIMESTAMPTZ AS shown_at,
    (json->>'position')::INTEGER AS position,
    json->>'algorithm_version' AS algorithm_version,
    json->>'feature_version' AS feature_version,
    json->'features' AS features,
    json AS impression
FROM read_ndjson_objects(?)
"""

SEARCHES = """
CREATE TABLE searches AS
SELECT DISTINCT recommendation_id::UUID AS recommendation_id,
       created_at::TIMESTAMPTZ AS searched_at, request_id AS search_request_id,
       user_id::UUID AS search_user_id, source AS search_source, query,
       to_json(s) AS search_event
FROM read_csv(?, header=true, all_varchar=true) s
"""


def export(
    events: Path, journals: list[Path], output: Path, *, searches: Path | None = None
) -> None:
    output.mkdir(parents=True, exist_ok=True)
    marker = output / ".movie-activity"
    if any(output.iterdir()) and not marker.is_file():
        raise ValueError("Use a separate empty snapshot directory")
    with duckdb.connect() as db, TemporaryDirectory(dir=output) as tmp:
        db.execute("SET TimeZone='UTC'")
        db.execute(EVENTS, [str(events)])
        db.execute(SHOWS, [[str(path) for path in journals]])
        db.execute(
            "ALTER TABLE events ADD PRIMARY KEY(user_id, request_id, action_index)"
        )
        db.execute("ALTER TABLE shows ADD PRIMARY KEY(recommendation_id, movie_id)")
        db.execute("ALTER TABLE shows ALTER shown_at SET NOT NULL")
        db.execute("ALTER TABLE events ALTER occurred_at SET NOT NULL")
        db.execute("""CREATE VIEW reactions AS
            SELECT * FROM shows FULL OUTER JOIN events USING (recommendation_id, movie_id)""")
        if searches is None:
            db.execute("""CREATE TABLE activity AS
                SELECT COALESCE(shown_at, occurred_at)::DATE AS day, * FROM reactions""")
        else:
            db.execute(SEARCHES, [str(searches)])
            db.execute("ALTER TABLE searches ALTER searched_at SET NOT NULL")
            db.execute("CREATE UNIQUE INDEX search_uuid ON searches(recommendation_id)")
            db.execute("""CREATE TABLE activity AS
                SELECT COALESCE(shown_at, occurred_at, searched_at)::DATE AS day, *
                FROM reactions FULL OUTER JOIN searches USING (recommendation_id)""")
        days: list[date] = [
            row[0] for row in db.execute("SELECT DISTINCT day FROM activity").fetchall()
        ]
        for day in days:
            target = Path(tmp) / f"{day}.parquet"
            db.execute(
                """COPY (SELECT * FROM activity WHERE day=?
                    ORDER BY shown_at,recommendation_id,movie_id,occurred_at,user_id,request_id,action_index)
                    TO ? (FORMAT PARQUET, COMPRESSION ZSTD)""",
                [day, str(target)],
            )
        marker.touch()
        for path in Path(tmp).glob("*.parquet"):
            path.replace(output / path.name)
        # Only this tool's daily files in a dedicated snapshot directory.
        current = {str(day) for day in days}
        for path in output.glob("????-??-??.parquet"):
            if path.stem not in current:
                path.unlink()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("events", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("journals", type=Path, nargs="+")
    parser.add_argument(
        "--searches",
        type=Path,
        help="PostgreSQL search_events CSV with header (contains query text)",
    )
    args = parser.parse_args()
    export(args.events, args.journals, args.output, searches=args.searches)
