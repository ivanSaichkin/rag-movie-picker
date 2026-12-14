import csv
import json
from contextlib import closing
from unittest.mock import Mock

import pytest
from qdrant_client import QdrantClient

from movie_rag.adapters.dataset import load_documents
from movie_rag.adapters.qdrant_store import QdrantStore
from movie_rag.config import ServiceSettings
from movie_rag.indexing import import_index, read_manifest
from movie_rag.main import build_handler
from rag.v1 import rag_pb2 as pb


def write_csv(path, rows):
    fields = ["id", "title", "overview", "genres", "keywords", "release_date", "vote_average", "vote_count"]
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def row(movie_id=1, **changes):
    return {
        "id": movie_id,
        "title": "Space",
        "overview": "Space adventure",
        "genres": "[]",
        "keywords": "[]",
        "release_date": "",
        "vote_average": "0",
        "vote_count": "0",
        **changes,
    }


def test_duplicate_ids_are_rejected_and_empty_overview_retained(tmp_path):
    path = tmp_path / "movies.csv"
    write_csv(path, [row(overview="")])
    assert load_documents(path)[0].text == "Space"
    write_csv(path, [row(), row()])
    with pytest.raises(ValueError, match="duplicate"):
        load_documents(path)


@pytest.fixture
def settings(tmp_path):
    path = tmp_path / "movies.csv"
    write_csv(
        path,
        [
            row(1, title="Космос", overview="полёт на Марс", release_date="2015-10-01"),
            row(2, title="Garden", overview="comedy", release_date="1995-01-01"),
        ],
    )
    return ServiceSettings(
        index={"dataset_path": path, "enabled_vectors": ["bm25", "transformer"], "state_dir": tmp_path, "batch_size": 1},
        search={},
    )


@pytest.mark.integration
@pytest.mark.parametrize("strategy", ["hybrid", "bm25", "transformer"])
def test_index_roundtrip_and_manifest_guard(settings, strategy, monkeypatch):
    settings.search = settings.search.model_copy(update={"default_strategy": strategy})
    if strategy != "hybrid":
        settings.index.enabled_vectors = {strategy}
    dense = Mock() if strategy != "bm25" else None
    if dense:
        dense.encode_documents.side_effect = lambda texts: [[1.0] + [0.0] * 383 for text in texts]
        dense.encode_query.return_value = [1.0] + [0.0] * 383
        monkeypatch.setattr("movie_rag.encoders.e5.E5Encoder.__init__", lambda self, **kwargs: None)
        monkeypatch.setattr("movie_rag.encoders.e5.E5Encoder.encode_query", dense.encode_query)
    with closing(QdrantClient(":memory:")) as client:
        store = QdrantStore(client, settings.qdrant.collection)
        path = settings.index.state_dir / "manifest.json"
        import_index(settings, store, dense)
        import_index(settings, store, dense)
        handler = build_handler(settings, path, client)
        context = Mock()
        context.time_remaining.return_value = None
        context.invocation_metadata.return_value = []
        result = handler.Recommend(pb.RecommendRequest(query="космос", filters=pb.Filters(year_from=2010)), context)
        assert [item.movie.movie_id for item in result.items] == [1]
        assert result.strategy_used == strategy
        assert store.get_movie(2).title == "Garden"
        manifest = read_manifest(path)
        manifest["catalog"]["movie_count"] = 7
        path.write_text(json.dumps(manifest), encoding="utf-8")
        with pytest.raises(ValueError, match="fingerprint"):
            read_manifest(path)


@pytest.mark.integration
def test_failed_import_can_resume_but_not_serve(settings):
    with closing(QdrantClient(":memory:")) as client:
        store = QdrantStore(client, settings.qdrant.collection)
        dense = Mock()
        dense.encode_documents.side_effect = [[[1.0] * 384], RuntimeError("inference failed")]
        with pytest.raises(RuntimeError):
            import_index(settings, store, dense)
        path = settings.index.state_dir / "manifest.json"
        assert not path.exists()
        dense.encode_documents.side_effect = [[[1.0] * 384]]
        import_index(settings, store, dense)
        assert read_manifest(path)["catalog"]["movie_count"] == 2
        write_csv(settings.index.dataset_path, [row(9)])
        with pytest.raises(ValueError, match="different"):
            import_index(settings, store, dense)
        assert store.get_movie(1).title == "Космос"


@pytest.mark.integration
def test_refuses_unrelated_collection(settings):
    with closing(QdrantClient(":memory:")) as client:
        store = QdrantStore(client, settings.qdrant.collection)
        store.create(sparse=True, dimension=None)
        with pytest.raises(ValueError, match="unrelated"):
            import_index(settings, store, Mock())
        assert not (settings.index.state_dir / "manifest.json").exists()


def test_bm25_cli_without_transformers(tmp_path, monkeypatch):
    from movie_rag.main import run

    write_csv(tmp_path / "movies.csv", [row()])
    config = tmp_path / "config.toml"
    config.write_text(
        '[index]\nenabled_vectors=["bm25"]\nstate_dir="state"\n[search]\ndefault_strategy="bm25"\n'
        '[qdrant]\npath="local"\ncollection="standalone"\n',
        encoding="utf-8",
    )
    monkeypatch.setattr("movie_rag.main.E5Encoder", Mock(side_effect=AssertionError("unneeded model")))
    run("import", config)
    assert read_manifest(tmp_path / "state" / "manifest.json")["catalog"]["movie_count"] == 1
