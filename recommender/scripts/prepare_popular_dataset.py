"""Build a compact TMDB CSV from the local popular movie export."""

import argparse
import csv
import gzip
import json
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

FIELDS = ("id", "title", "original_title", "overview", "genres", "release_date", "vote_average", "vote_count")
GENRES = {
    28: "Action",
    12: "Adventure",
    16: "Animation",
    35: "Comedy",
    80: "Crime",
    99: "Documentary",
    18: "Drama",
    10751: "Family",
    14: "Fantasy",
    36: "History",
    27: "Horror",
    10402: "Music",
    9648: "Mystery",
    10749: "Romance",
    878: "Science Fiction",
    10770: "TV Movie",
    53: "Thriller",
    10752: "War",
    37: "Western",
}


def read_details(path: Path) -> dict:
    with gzip.open(path) as stream:
        movie = json.load(stream)
    if path.name != f"{movie['id']}.json.gz":
        raise ValueError(f"Unexpected movie ID in {path}")
    row = {key: movie.get(key) for key in FIELDS}
    translations = movie["translations"]["translations"]
    for key in ("title", "overview"):
        for language in ("ru", "en", movie["original_language"]):
            values = (item["data"].get(key) for item in translations if item["iso_639_1"] == language)
            value = next((value.strip() for value in values if value and value.strip()), None)
            if value:
                row[key] = value
                break
            if language == "ru" and row[key] and movie["original_language"] == "ru":
                break
    row["title"] = row["title"] or row["original_title"]
    for genre in row["genres"]:
        genre["name"] = GENRES.get(genre["id"], genre["name"])
    row["genres"] = json.dumps(row["genres"], ensure_ascii=False)
    return row


def prepare(source: Path, destination: Path, workers: int) -> None:
    if destination.suffix.lower() != ".csv":
        raise ValueError("Expected a CSV output path")
    summary = json.loads((source / "summary.json").read_text(encoding="utf-8"))
    with (source / "index.jsonl").open(encoding="utf-8") as stream:
        ids = [int(json.loads(line)["movie_id"]) for line in stream]
    if summary["state"] != "complete" or not ids or len(ids) != summary["saved"] or len(set(ids)) != len(ids):
        raise ValueError("Incomplete TMDB export or duplicate movie IDs")
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_suffix(".tmp")
    paths = (source / "details" / f"{movie_id}.json.gz" for movie_id in ids)
    with ProcessPoolExecutor(workers) as pool, temporary.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=FIELDS)
        writer.writeheader()
        for count, row in enumerate(pool.map(read_details, paths, chunksize=100), 1):
            writer.writerow(row)
            if count % 5000 == 0:
                print(f"{count}/{len(ids)}", flush=True)
    temporary.replace(destination)


if __name__ == "__main__":
    root = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=root.parents[1] / "data/raw/TMDB 75000 Popular")
    parser.add_argument("--output", type=Path, default=root / ".state-75k/movies.csv")
    parser.add_argument("--workers", type=int, default=6)
    args = parser.parse_args()
    prepare(args.source, args.output, args.workers)
