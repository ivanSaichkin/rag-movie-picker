import argparse
import logging
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path

import grpc
import httpx
from grpc_health.v1 import health, health_pb2, health_pb2_grpc
from qdrant_client import QdrantClient

from movie_rag.adapters.grpc_handler import RagHandler
from movie_rag.adapters.openrouter import OpenRouterClient, read_api_key
from movie_rag.adapters.qdrant_store import QdrantStore
from movie_rag.config import ServiceSettings, load_config
from movie_rag.encoders.bm25 import BM25Encoder, BM25State
from movie_rag.encoders.bm25_tokenizer import BM25Tokenizer
from movie_rag.encoders.e5 import E5Encoder
from movie_rag.indexing import import_index, read_manifest, verify_index
from movie_rag.movie_titles import MovieTitles
from movie_rag.query import prepare_query
from movie_rag.ranking.llm_ranker import LLMRanker
from movie_rag.ranking.mood import MoodIndex, MoodProvider
from movie_rag.ranking.ratings import rating_features
from movie_rag.ranking.weighted import FeatureProvider
from movie_rag.recommender import Recommender
from movie_rag.retrieval import RetrievalPipeline
from rag.v1 import rag_pb2 as pb
from rag.v1 import rag_pb2_grpc as rpc


def build_handler(
    settings: ServiceSettings, manifest_path: Path, client: QdrantClient, *, ranker: LLMRanker | None = None
) -> RagHandler:
    if settings.llm.enabled != (ranker is not None):
        raise ValueError("Supply a ranker exactly when LLM ranking is enabled")
    manifest = read_manifest(manifest_path)
    indexed = manifest["config"]
    vectors = settings.index.enabled_vectors
    if indexed != settings.index_config() or set(manifest["vector_schema"]["enabled_vectors"]) != vectors:
        raise ValueError("Configured index does not match the manifest")
    store = QdrantStore(client, settings.qdrant.collection)
    verify_index(store, manifest)

    sparse = None
    dense = None
    if "bm25" in vectors:
        state = BM25State(**manifest["bm25"])
        if (state.k1, state.b, state.tokenizer) != (settings.bm25.k1, settings.bm25.b, settings.bm25.tokenizer):
            raise ValueError("BM25 parameters do not match the index")
        if state.n != manifest["catalog"]["movie_count"]:
            raise ValueError("BM25 corpus size does not match the catalog")
        sparse = BM25Encoder(BM25Tokenizer(), state)
    if "transformer" in vectors:
        if manifest["vector_schema"]["dimension"] != E5Encoder.DIMENSION:
            raise ValueError("E5 dimension does not match the index")
        dense = E5Encoder(**settings.transformer.model_dump())

    search = settings.search
    catalog = pb.Catalog(
        movie_count=manifest["catalog"]["movie_count"],
        genres=manifest["catalog"]["genres"],
        year_from=manifest["catalog"].get("year_from"),
        year_to=manifest["catalog"].get("year_to"),
        available_strategies=settings.available_strategies,
        default_strategy=search.default_strategy,
        default_results=search.default_results,
        max_results=search.max_results,
        max_candidates=search.max_candidates,
    )
    titles = (
        MovieTitles.from_csv(settings.index.dataset_path, dataset_sha256=manifest["dataset_sha256"])
        if search.movie_titles
        else None
    )
    pipeline = RetrievalPipeline(
        sparse,
        dense,
        store,
        movie_titles=titles,
        rrf_k=search.rrf_k,
        bm25_weight=search.rrf_bm25_weight,
        e5_weight=search.rrf_e5_weight,
    )
    features: dict[str, FeatureProvider] = {}
    if search.rerank and search.mood_weight:
        if dense is None:
            raise ValueError("Mood ranking requires an E5 index")
        features["mood"] = MoodProvider(
            settings.index.state_dir / "mood-v1.npz",
            MoodIndex.from_manifest(manifest),
            dense,
            weight=search.mood_weight,
            standardize=search.mood_standardize,
        )
    if search.rerank and (search.quality_weight or search.popularity_weight):
        features.update(rating_features(search, settings.index.dataset_path, manifest["dataset_sha256"]))
    recommender = Recommender(
        pipeline,
        search,
        movie_count=catalog.movie_count,
        ranker=ranker,
        features=features,
        query_preparer=prepare_query if search.query_preparer else None,
    )
    return RagHandler(recommender, catalog, movie_reader=store, timeout_seconds=settings.server.request_timeout_seconds)


def run(command: str, config_path: Path) -> None:
    settings = load_config(config_path)
    base = config_path.resolve().parent
    qdrant = settings.qdrant
    client = (
        QdrantClient(path=str(qdrant.path))
        if qdrant.path is not None
        else QdrantClient(url=qdrant.url, timeout=60 if command == "import" else 5)
    )
    with ExitStack() as stack:
        stack.callback(client.close)
        if command == "import":
            encoder = E5Encoder(**settings.transformer.model_dump()) if "transformer" in settings.index.enabled_vectors else None
            import_index(settings, QdrantStore(client, qdrant.collection), encoder)
            return
        ranker = None
        if settings.llm.enabled:
            http = stack.enter_context(httpx.Client())
            key = read_api_key(settings.llm.api_key_env, base / ".env")
            ranker = LLMRanker(
                OpenRouterClient(http, settings.llm, key),
                context_bytes=settings.llm.context_bytes,
                titles_only=settings.llm.titles_only,
            )
        handler = build_handler(settings, settings.index.state_dir / "manifest.json", client, ranker=ranker)
        workers = stack.enter_context(ThreadPoolExecutor(max_workers=settings.server.workers))
        server = grpc.server(workers)
        rpc.add_RagServiceServicer_to_server(handler, server)
        health_service = health.HealthServicer()
        health_pb2_grpc.add_HealthServicer_to_server(health_service, server)
        for name in ("", pb.DESCRIPTOR.services_by_name["RagService"].full_name):
            health_service.set(name, health_pb2.HealthCheckResponse.SERVING)
        server.add_insecure_port(settings.server.address)
        server.start()
        logging.info("Serving rag.v1.RagService on %s", settings.server.address)
        try:
            server.wait_for_termination()
        except KeyboardInterrupt:
            pass
        finally:
            health_service.enter_graceful_shutdown()
            server.stop(grace=5).wait()


def main() -> None:
    parser = argparse.ArgumentParser(description="Index a movie catalog or serve recommendations over gRPC")
    parser.add_argument("command", choices=["import", "serve"])
    parser.add_argument("--config", type=Path, default=Path("config.toml"))
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    run(args.command, args.config)


if __name__ == "__main__":
    main()
