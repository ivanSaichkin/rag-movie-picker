import hashlib
import json
import logging
from dataclasses import asdict
from pathlib import Path

from filelock import FileLock

from movie_rag.adapters.dataset import Document, load_documents
from movie_rag.adapters.storage import IndexPoint, IndexWriter
from movie_rag.config import ServiceSettings
from movie_rag.encoders.base import DenseVector, TextEncoder
from movie_rag.encoders.bm25 import BM25Encoder, BM25State
from movie_rag.encoders.bm25_tokenizer import BM25Tokenizer
from movie_rag.encoders.e5 import E5Encoder


def fingerprint(manifest: dict) -> str:
    content = {key: value for key, value in manifest.items() if key not in {"index_id", "status", "truncated_documents"}}
    content["catalog"] = {key: value for key, value in manifest["catalog"].items() if key != "max_candidates"}
    return hashlib.sha256(json.dumps(content, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def read_manifest(path: Path) -> dict:
    manifest = json.loads(path.read_text(encoding="utf-8"))
    if manifest["version"] != 2 or manifest["status"] != "ready":
        raise ValueError("Expected a ready v2 index manifest")
    if fingerprint(manifest) != manifest["index_id"]:
        raise ValueError("Index manifest fingerprint mismatch")
    return manifest


def verify_index(store: IndexWriter, manifest: dict) -> None:
    schema = manifest["vector_schema"]
    store.verify(
        sparse="bm25" in schema["enabled_vectors"],
        dimension=schema["dimension"],
        count=manifest["catalog"]["movie_count"],
        index_id=manifest["index_id"],
    )


def _catalog(documents: list[Document]) -> dict:
    genres = {genre.id: genre.name for doc in documents for genre in doc.movie.genres}
    years = [doc.movie.year for doc in documents if doc.movie.year is not None]
    return {
        "movie_count": len(documents),
        "genres": [{"id": key, "name": genres[key]} for key in sorted(genres)],
        "year_from": min(years, default=None),
        "year_to": max(years, default=None),
    }


def _write_json(path: Path, data: dict) -> None:
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    temporary.replace(path)


def import_index(settings: ServiceSettings, store: IndexWriter, dense: TextEncoder[DenseVector] | None) -> None:
    index = settings.index
    if ("transformer" in index.enabled_vectors) != (dense is not None):
        raise ValueError("Dense encoder and enabled vectors disagree")
    index.state_dir.mkdir(parents=True, exist_ok=True)
    with FileLock(index.state_dir / "import.lock", timeout=0):
        _import_locked(settings, store, dense)


def _import_locked(settings: ServiceSettings, store: IndexWriter, dense: TextEncoder[DenseVector] | None) -> None:
    index = settings.index
    path = index.state_dir / "manifest.json"
    checkpoint = index.state_dir / "progress.json"
    with index.dataset_path.open("rb") as stream:
        checksum = hashlib.file_digest(stream, "sha256").hexdigest()
    config = settings.index_config()
    if path.exists():
        manifest = read_manifest(path)
        if manifest["config"] != config or manifest.get("dataset_sha256") != checksum:
            raise ValueError("Existing index uses a different configuration or dataset. Choose a new state_dir and collection.")
        verify_index(store, manifest)
        logging.info("Index already up to date")
        return

    documents = load_documents(index.dataset_path)
    manifest, sparse = _prepare_manifest(settings, documents, checksum)
    start = _resume_offset(store, checkpoint, manifest)
    index_id = manifest["index_id"]
    for offset in range(start, len(documents), index.batch_size):
        batch = documents[offset : offset + index.batch_size]
        points = _encode_batch(batch, sparse, dense)
        store.upsert(points, index_id)
        written = offset + len(batch)
        _write_json(checkpoint, {"index_id": index_id, "offset": written})
        logging.info("Indexed %d/%d movies", written, len(documents))

    manifest["status"] = "ready"
    verify_index(store, manifest)
    _write_json(path, manifest)
    checkpoint.unlink()


def _prepare_manifest(settings: ServiceSettings, documents: list[Document], checksum: str) -> tuple[dict, BM25Encoder | None]:
    dimension = E5Encoder.DIMENSION if "transformer" in settings.index.enabled_vectors else None
    config = settings.index_config()
    manifest = {
        "version": 2,
        "config": config,
        "dataset_sha256": checksum,
        "catalog": _catalog(documents),
        "vector_schema": {"enabled_vectors": config["vectors"], "dimension": dimension},
    }
    sparse = None
    if "bm25" in settings.index.enabled_vectors:
        tokenizer = BM25Tokenizer()
        state = BM25State.fit(tokenizer, [doc.text for doc in documents], k1=settings.bm25.k1, b=settings.bm25.b)
        manifest["bm25"] = asdict(state)
        sparse = BM25Encoder(tokenizer, state)

    manifest["index_id"] = fingerprint(manifest)
    return manifest, sparse


def _resume_offset(store: IndexWriter, checkpoint: Path, manifest: dict) -> int:
    index_id = manifest["index_id"]
    schema = manifest["vector_schema"]
    start = 0
    if store.exists():
        if not checkpoint.exists():
            raise ValueError("Refusing to overwrite an unrelated collection")
        progress = json.loads(checkpoint.read_text(encoding="utf-8"))
        if progress["index_id"] != index_id:
            raise ValueError("Unfinished import belongs to a different dataset or configuration")
        start = progress["offset"]
        if not 0 <= start <= manifest["catalog"]["movie_count"]:
            raise ValueError("Invalid import offset")
    else:
        _write_json(checkpoint, {"index_id": index_id, "offset": 0})
        store.create(sparse="bm25" in schema["enabled_vectors"], dimension=schema["dimension"])

    return start


def _encode_batch(batch: list[Document], sparse: BM25Encoder | None, dense: TextEncoder[DenseVector] | None) -> list[IndexPoint]:
    texts = [doc.text for doc in batch]
    lexical = sparse.encode_documents(texts) if sparse else [None] * len(batch)
    semantic = dense.encode_documents(texts) if dense else [None] * len(batch)
    return [IndexPoint(doc.movie, bm, vector) for doc, bm, vector in zip(batch, lexical, semantic, strict=True)]
