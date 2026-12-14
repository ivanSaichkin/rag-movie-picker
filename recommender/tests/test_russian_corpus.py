import csv
import json

import pytest
from test_import import row, write_csv

from scripts.prepare_russian_dataset import prepare


def test_enrichment_joins_by_id_and_preserves_fallback_and_ratings(tmp_path):
    source, enrichment, destination = (tmp_path / name for name in ("source.csv", "enriched.json", "ru.csv"))
    write_csv(source, [row(2, title="Untranslated", vote_count=10, vote_average=7), row(1, title="Space")])
    enrichment.write_text(
        json.dumps({"movies": [{"movie_id": 1, "title_ru": "Космос", "overview_ru": "Полёт."}]}), encoding="utf-8"
    )
    stats = prepare(source, enrichment, destination)
    with destination.open(encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert rows[0]["title"] == "Untranslated" and rows[0]["vote_average"] == "7"
    assert rows[1]["title"] == "Космос" and rows[1]["overview"] == "Полёт."
    assert stats["russian_overviews"] == 1 and stats["fallback_ids"] == [2]
    with pytest.raises(ValueError, match="overwrite"):
        prepare(source, enrichment, source)
