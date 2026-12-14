"""Project existing E5 cache batches in CSV order, without re-encoding movies."""

import argparse
import csv
import hashlib
from pathlib import Path
from tempfile import NamedTemporaryFile

import numpy as np

from movie_rag.config import ServiceSettings, load_config
from movie_rag.encoders.base import DenseVector, TextEncoder
from movie_rag.encoders.e5 import E5Encoder
from movie_rag.indexing import read_manifest
from movie_rag.ranking.mood import DESCRIPTIONS, MoodIndex, validate_vectors


def prepare(settings: ServiceSettings, encoder: TextEncoder[DenseVector]) -> Path:
    config = settings.index
    directory = config.state_dir
    manifest = read_manifest(directory / "manifest.json")
    index = MoodIndex.from_manifest(manifest)
    with config.dataset_path.open("rb") as source:
        checksum = hashlib.file_digest(source, "sha256").hexdigest()
    if manifest["config"] != settings.index_config() or checksum != manifest["dataset_sha256"]:
        raise ValueError("Mood dataset or configuration mismatch")
    with config.dataset_path.open(encoding="utf-8-sig", newline="") as source:
        ids = np.fromiter((int(row["id"]) for row in csv.DictReader(source)), dtype=np.int64)
    if len(ids) != index.count or np.any(ids <= 0) or len(np.unique(ids)) != index.count:
        raise ValueError("Invalid mood catalog")
    axes = np.asarray(encoder.encode_documents(DESCRIPTIONS), dtype=np.float32)
    validate_vectors(axes, len(DESCRIPTIONS))
    profiles = np.empty((index.count, len(axes)), dtype=np.float32)
    for offset in range(0, index.count, config.batch_size):
        batch = profiles[offset : offset + config.batch_size]
        vectors = np.load(directory / f"e5-{offset}.npy", allow_pickle=False, mmap_mode="r")
        validate_vectors(vectors, len(batch))
        batch[:] = vectors @ axes.T
    order = np.argsort(ids)
    output = directory / "mood-v1.npz"
    with NamedTemporaryFile(dir=directory, delete_on_close=False) as temporary:
        np.savez(temporary, **index.metadata(), ids=ids[order], axes=axes, profiles=profiles[order])
        temporary.close()
        Path(temporary.name).replace(output)
    return output


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=Path("config.baseline.toml"))
    settings = load_config(parser.parse_args().config)
    encoder = E5Encoder(device=settings.transformer.device, batch_size=settings.transformer.batch_size, local_only=True)
    print(prepare(settings, encoder))


if __name__ == "__main__":
    main()
