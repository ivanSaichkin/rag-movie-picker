from collections.abc import Generator
from contextlib import contextmanager

from httpx import TransportError
from pydantic import TypeAdapter
from qdrant_client import QdrantClient, models
from qdrant_client.common.client_exceptions import ResourceExhaustedResponse
from qdrant_client.http.exceptions import ResponseHandlingException, UnexpectedResponse

from movie_rag.adapters.storage import IndexPoint, IndexWriter, MovieReader, SearchStore
from movie_rag.encoders.base import DenseVector, SparseVector
from movie_rag.models import Filters, Movie, SearchHit

_movie_payload = TypeAdapter(Movie)


@contextmanager
def _qdrant_request() -> Generator[None, None, None]:
    try:
        yield
    except ResponseHandlingException as exc:
        if not isinstance(exc.source, TransportError):
            raise
        raise ConnectionError("Qdrant transport unavailable") from exc
    except UnexpectedResponse as exc:
        if exc.status_code not in (408, 429) and (exc.status_code or 0) < 500:
            raise
        raise ConnectionError("Qdrant temporarily unavailable") from exc
    except ResourceExhaustedResponse as exc:
        raise ConnectionError("Qdrant capacity exhausted") from exc


class QdrantStore(SearchStore, MovieReader, IndexWriter):
    def __init__(self, client: QdrantClient, collection: str) -> None:
        self._client = client
        self._collection = collection

    def exists(self) -> bool:
        return self._client.collection_exists(self._collection)

    def create(self, *, sparse: bool, dimension: int | None) -> None:
        vectors = {"semantic": models.VectorParams(size=dimension, distance=models.Distance.COSINE)} if dimension else {}
        self._client.create_collection(
            self._collection,
            vectors_config=vectors,
            sparse_vectors_config={"bm25": models.SparseVectorParams()} if sparse else {},
        )

    def upsert(self, points: list[IndexPoint], index_id: str) -> None:
        batch = []
        for point in points:
            vectors = {}
            if point.sparse is not None:
                vectors["bm25"] = models.SparseVector(indices=point.sparse.indices, values=point.sparse.values)
            if point.dense is not None:
                vectors["semantic"] = point.dense
            payload = _movie_payload.dump_python(point.movie)
            payload.update(index_id=index_id, genre_ids=[genre.id for genre in point.movie.genres])
            batch.append(models.PointStruct(id=point.movie.movie_id, vector=vectors, payload=payload))
        self._client.upsert(self._collection, points=batch, wait=True)

    def verify(self, *, sparse: bool, dimension: int | None, index_id: str, count: int) -> None:
        params = self._client.get_collection(self._collection).config.params
        dense = params.vectors or {}
        lexical = params.sparse_vectors or {}
        if (
            not isinstance(dense, dict)
            or set(dense) != ({"semantic"} if dimension else set())
            or set(lexical) != ({"bm25"} if sparse else set())
        ):
            raise ValueError("Qdrant named vectors do not match the manifest")
        if dense and (dense["semantic"].size != dimension or dense["semantic"].distance != models.Distance.COSINE):
            raise ValueError("Qdrant dense vector configuration mismatch")
        if sparse and lexical["bm25"].modifier is not None:
            raise ValueError("Qdrant must use the BM25 weights from the encoder")
        match_index = models.Filter(must=[models.FieldCondition(key="index_id", match=models.MatchValue(value=index_id))])
        if (
            self._client.count(self._collection, exact=True).count != count
            or self._client.count(self._collection, count_filter=match_index, exact=True).count != count
        ):
            raise ValueError("Qdrant collection and manifest refer to different indexes")

    def get_movie(self, movie_id: int) -> Movie | None:
        with _qdrant_request():
            points = self._client.retrieve(self._collection, ids=[movie_id], with_payload=True, with_vectors=False)
        return _movie_payload.validate_python(points[0].payload) if points else None

    def search_sparse(self, vector: SparseVector, *, filters: Filters, limit: int) -> list[SearchHit]:
        if len(vector.indices) != len(vector.values):
            raise ValueError("Sparse vector indices and values must have the same length")
        query = models.SparseVector(indices=vector.indices, values=vector.values)
        return self._search(query, "bm25", filters, limit)

    def search_dense(self, vector: DenseVector, *, filters: Filters, limit: int) -> list[SearchHit]:
        if not vector:
            raise ValueError("Dense query vector must not be empty")
        return self._search(vector, "semantic", filters, limit)

    def search_similar(self, movie_id: int, *, sparse: bool, filters: Filters, limit: int) -> list[SearchHit]:
        # Qdrant skips the source point for ID queries. Searching by its vector keeps it eligible under the same filters.
        name = "bm25" if sparse else "semantic"
        with _qdrant_request():
            points = self._client.retrieve(self._collection, ids=[movie_id], with_payload=False, with_vectors=[name])
        vectors = points[0].vector if points else None
        if not isinstance(vectors, dict) or name not in vectors:
            raise RuntimeError(f"Missing {name} vector for movie {movie_id}")
        return self._search(vectors[name], name, filters, limit)

    def _search(self, query: DenseVector | models.SparseVector, name: str, filters: Filters, limit: int) -> list[SearchHit]:
        if limit < 1:
            raise ValueError("Search limit must be positive")
        if isinstance(query, models.SparseVector) and not query.indices:
            return []
        with _qdrant_request():
            result = self._client.query_points(
                collection_name=self._collection,
                query=query,
                using=name,
                query_filter=_query_filter(filters),
                limit=limit,
                with_payload=True,
                with_vectors=False,
            )
        hits = [
            SearchHit(movie=_movie_payload.validate_python(point.payload), score=point.score)
            for point in result.points
            if name != "bm25" or point.score > 0
        ]
        return sorted(hits, key=lambda hit: (-hit.score, hit.movie.movie_id))


def _query_filter(filters: Filters) -> models.Filter | None:
    conditions = []
    if filters.genre_ids:
        conditions.append(models.FieldCondition(key="genre_ids", match=models.MatchAny(any=filters.genre_ids)))
    if filters.year_from is not None or filters.year_to is not None:
        conditions.append(models.FieldCondition(key="year", range=models.Range(gte=filters.year_from, lte=filters.year_to)))
    if filters.min_rating is not None:
        conditions.append(models.FieldCondition(key="rating", range=models.Range(gte=filters.min_rating)))
    return models.Filter(must=conditions) if conditions else None
