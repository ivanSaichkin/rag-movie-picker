import argparse
import hashlib
import json
import logging
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path

import grpc
import httpx
from qdrant_client import QdrantClient, models

from movie_rag.adapters.grpc_handler import RagHandler
from movie_rag.adapters.openrouter import OpenRouterClient, read_api_key
from movie_rag.adapters.qdrant_store import QdrantStore
from movie_rag.config import ServiceSettings, load_config
from movie_rag.encoders.bm25 import BM25Encoder, BM25State
from movie_rag.encoders.bm25_tokenizer import BM25Tokenizer
from movie_rag.ranking.llm_ranker import LLMRanker
from movie_rag.recommender import Recommender
from movie_rag.retrieval import RetrievalPipeline
from rag.v1 import rag_pb2 as pb
from rag.v1 import rag_pb2_grpc as rpc


def _read_manifest(path: Path) -> dict:
    manifest = json.loads(path.read_text(encoding="utf-8"))
    if manifest["version"] != 2 or manifest["status"] != "ready":
        raise ValueError("Expected a ready v2 index manifest")
    # Runtime limits and status are excluded from the v2 index fingerprint.
    content = {key: value for key, value in manifest.items() if key not in {"index_id", "status", "truncated_documents"}}
    content["catalog"] = {key: value for key, value in manifest["catalog"].items() if key != "max_candidates"}
    fingerprint = hashlib.sha256(json.dumps(content, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    if fingerprint != manifest["index_id"]:
        raise ValueError("Index manifest fingerprint mismatch")
    return manifest


def _verify_collection(client: QdrantClient, collection: str, manifest: dict) -> None:
    vectors = manifest["vector_schema"]["enabled_vectors"]
    params = client.get_collection(collection).config.params
    dense = params.vectors or {}
    sparse = params.sparse_vectors or {}
    expected_dense = {"semantic"} if "transformer" in vectors else set()
    expected_sparse = {"bm25"} if "bm25" in vectors else set()
    if not isinstance(dense, dict) or set(dense) != expected_dense or set(sparse) != expected_sparse:
        raise ValueError("Qdrant named vectors do not match the manifest")
    if dense and (
        dense["semantic"].size != manifest["vector_schema"]["dimension"] or dense["semantic"].distance != models.Distance.COSINE
    ):
        raise ValueError("Qdrant dense vector configuration mismatch")
    if sparse and sparse["bm25"].modifier is not None:
        raise ValueError("Qdrant must use the BM25 weights from the encoder")
    match_index = models.Filter(must=[models.FieldCondition(key="index_id", match=models.MatchValue(value=manifest["index_id"]))])
    count = manifest["catalog"]["movie_count"]
    if (
        client.count(collection, exact=True).count != count
        or client.count(collection, count_filter=match_index, exact=True).count != count
    ):
        raise ValueError("Qdrant collection and manifest refer to different indexes")


def build_handler(
    settings: ServiceSettings, manifest_path: Path, client: QdrantClient, *, ranker: LLMRanker | None = None
) -> RagHandler:
    if settings.llm.enabled != (ranker is not None):
        raise ValueError("Supply a ranker exactly when LLM ranking is enabled")
    manifest = _read_manifest(manifest_path)
    indexed = manifest["config"]
    vectors = settings.index.enabled_vectors
    if indexed["collection"] != settings.qdrant.collection or set(manifest["vector_schema"]["enabled_vectors"]) != vectors:
        raise ValueError("Configured index does not match the manifest")
    strategies: list[str] = sorted(vectors)
    if len(vectors) == 2:
        strategies.append("hybrid")
    if settings.search.default_strategy not in strategies:
        raise ValueError("Default strategy is unavailable in this index")
    _verify_collection(client, settings.qdrant.collection, manifest)

    sparse = None
    dense = None
    if "bm25" in vectors:
        state = BM25State(**manifest["bm25"])
        if state.n != manifest["catalog"]["movie_count"]:
            raise ValueError("BM25 corpus size does not match the catalog")
        sparse = BM25Encoder(BM25Tokenizer(), state)
    if "transformer" in vectors:
        from movie_rag.encoders.e5 import E5Encoder

        if (indexed["transformer"]["model"], indexed["transformer"]["revision"]) != (E5Encoder.MODEL_ID, E5Encoder.REVISION):
            raise ValueError("E5 model or revision does not match the index")
        dense = E5Encoder(**settings.transformer.model_dump())

    search = settings.search
    catalog = pb.Catalog(
        movie_count=manifest["catalog"]["movie_count"],
        genres=manifest["catalog"]["genres"],
        year_from=manifest["catalog"].get("year_from"),
        year_to=manifest["catalog"].get("year_to"),
        available_strategies=strategies,
        default_strategy=search.default_strategy,
        default_results=search.default_results,
        max_results=search.max_results,
        max_candidates=search.max_candidates,
    )
    store = QdrantStore(client, settings.qdrant.collection)
    pipeline = RetrievalPipeline(sparse, dense, store, rrf_k=search.rrf_k)
    recommender = Recommender(pipeline, search, movie_count=catalog.movie_count, ranker=ranker)
    return RagHandler(recommender, catalog, movie_reader=store, timeout_seconds=settings.server.request_timeout_seconds)


def serve(config_path: Path) -> None:
    settings = load_config(config_path)
    base = config_path.resolve().parent
    qdrant = settings.qdrant
    client = QdrantClient(path=str(base / qdrant.path)) if qdrant.path is not None else QdrantClient(url=qdrant.url, timeout=5)
    with ExitStack() as stack:
        stack.callback(client.close)
        ranker = None
        if settings.llm.enabled:
            http = stack.enter_context(httpx.Client())
            key = read_api_key(settings.llm.api_key_env, base / ".env")
            ranker = LLMRanker(OpenRouterClient(http, settings.llm, key), context_bytes=settings.llm.context_bytes)
        handler = build_handler(settings, base / settings.index.state_dir / "manifest.json", client, ranker=ranker)
        workers = stack.enter_context(ThreadPoolExecutor(max_workers=settings.server.workers))
        server = grpc.server(workers)
        rpc.add_RagServiceServicer_to_server(handler, server)
        server.add_insecure_port(settings.server.address)
        server.start()
        logging.info("Serving rag.v1.RagService on %s", settings.server.address)
        try:
            server.wait_for_termination()
        except KeyboardInterrupt:
            pass
        finally:
            server.stop(grace=5).wait()


def main() -> None:
    parser = argparse.ArgumentParser(description="Serve Movie Picker recommendations over gRPC")
    parser.add_argument("command", choices=["serve"])
    parser.add_argument("--config", type=Path, default=Path("config.toml"))
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    serve(args.config)


if __name__ == "__main__":
    main()
