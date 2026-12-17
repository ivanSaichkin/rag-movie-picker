import csv
import gzip
import json

import pytest

from scripts.prepare_popular_dataset import prepare, read_details


def test_popular_export_preserves_ids_and_language_fallbacks(tmp_path):
    details = tmp_path / "details"
    details.mkdir()
    (tmp_path / "summary.json").write_text('{"state":"complete","saved":2}')
    (tmp_path / "index.jsonl").write_text('{"movie_id":2}\n{"movie_id":1}\n')
    for movie_id in (1, 2):
        movie = {
            "id": movie_id,
            "original_title": "Journey",
            "title": "Journey",
            "overview": "",
            "original_language": "en",
            "vote_average": 7.4,
            "vote_count": 20,
            "genres": [{"id": 878, "name": "фантастика"}],
            "translations": {
                "translations": [
                    {"iso_639_1": "en", "data": {"overview": "English overview"}},
                    {"iso_639_1": "ru", "data": {"title": "Путешествие", "overview": "Полёт" if movie_id == 1 else ""}},
                ]
            },
        }
        with gzip.open(details / f"{movie_id}.json.gz", "wt", encoding="utf-8") as stream:
            json.dump(movie, stream)
    output = tmp_path / "movies.csv"
    prepare(tmp_path, output, workers=1)
    with output.open(encoding="utf-8", newline="") as stream:
        first, second = csv.DictReader(stream)
    assert [first["id"], second["id"]] == ["2", "1"]
    assert first["title"] == "Путешествие" and first["original_title"] == "Journey"
    assert first["overview"] == "English overview" and second["overview"] == "Полёт"
    assert json.loads(first["genres"]) == [{"id": 878, "name": "Science Fiction"}]
    assert first["vote_count"] == "20" and first["vote_average"] == "7.4"


def test_mismatched_detail_id(tmp_path):
    path = tmp_path / "1.json.gz"
    with gzip.open(path, "wt") as stream:
        json.dump({"id": 2}, stream)
    with pytest.raises(ValueError, match="ID"):
        read_details(path)


def test_partial_export_keeps_previous_csv(tmp_path):
    (tmp_path / "summary.json").write_text('{"state":"complete","saved":2}')
    (tmp_path / "index.jsonl").write_text('{"movie_id":1}\n{"movie_id":1}\n')
    output = tmp_path / "movies.csv"
    output.write_text("original")
    with pytest.raises(ValueError, match="duplicate"):
        prepare(tmp_path, output, workers=1)
    assert output.read_text() == "original"
