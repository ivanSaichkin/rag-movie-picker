import pytest
from qdrant_client import QdrantClient, models

from movie_rag.adapters.qdrant_store import QdrantStore
from movie_rag.encoders.base import SparseVector
from movie_rag.models import Filters, Genre, Movie, SearchHit

pytestmark = pytest.mark.integration


@pytest.fixture
def store():
    client = QdrantClient(":memory:")
    try:
        client.create_collection(
            "movies",
            vectors_config={"semantic": models.VectorParams(size=2, distance=models.Distance.COSINE)},
            sparse_vectors_config={"bm25": models.SparseVectorParams()},
        )
        points = []
        for movie_id, genre, year, rating, dense, weight in [
            (1, 10, 2015, 7.0, [0.6, 0.8], 2.0),
            (2, 20, 2020, 8.0, [0.0, 1.0], 3.0),
            (3, 30, 2018, 9.0, [1.0, 0.0], 8.0),
            (4, 10, 2014, 9.0, [1.0, 0.0], 8.0),
            (5, 10, 2021, 9.0, [1.0, 0.0], 8.0),
            (6, 10, 2018, None, [1.0, 0.0], 8.0),
        ]:
            points.append(
                models.PointStruct(
                    id=movie_id,
                    vector={"semantic": dense, "bm25": models.SparseVector(indices=[7], values=[weight])},
                    payload={
                        "movie_id": movie_id,
                        "title": f"Movie {movie_id}",
                        "year": year,
                        "rating": rating,
                        "genres": [{"id": genre, "name": str(genre)}],
                        "genre_ids": [genre],
                        "index_id": "test",
                    },
                )
            )
        client.upsert("movies", points, wait=True)
        yield QdrantStore(client, "movies")
    finally:
        client.close()


def test_filters_precede_top_k_in_both_branches(store):
    filters = Filters(genre_ids=[10, 20], year_from=2015, year_to=2020, min_rating=7.0)
    sparse = store.search_sparse(SparseVector([7], [2.0]), filters=filters, limit=1)
    assert sparse == [SearchHit(Movie(2, "Movie 2", 2020, [Genre(20, "20")], 8.0), 6.0)]
    dense = store.search_dense([1.0, 0.0], filters=filters, limit=2)
    assert [hit.movie.movie_id for hit in dense] == [1, 2]
    assert [hit.score for hit in dense] == pytest.approx([0.6, 0.0])


def test_unfiltered_sparse_keeps_raw_scores_and_breaks_ties_by_movie_id(store):
    hits = store.search_sparse(SparseVector([7], [1.0]), filters=Filters(), limit=6)
    assert [(hit.movie.movie_id, hit.score) for hit in hits] == [(3, 8), (4, 8), (5, 8), (6, 8), (2, 3), (1, 2)]


def test_no_matches(store):
    assert store.search_sparse(SparseVector([], []), filters=Filters(), limit=2) == []
    assert store.search_sparse(SparseVector([99], [1.0]), filters=Filters(), limit=2) == []
    assert store.search_dense([1.0, 0.0], filters=Filters(year_from=2030), limit=2) == []


@pytest.mark.parametrize("sparse", [True, False])
def test_similarity_keeps_the_source_movie_when_allowed(store, sparse):
    hits = store.search_similar(1, sparse=sparse, filters=Filters(year_to=2015), limit=2)
    assert {hit.movie.movie_id for hit in hits} == {1, 4}


def test_missing_source_vector_is_a_search_failure(store):
    with pytest.raises(RuntimeError, match="Missing semantic vector"):
        store.search_similar(999, sparse=False, filters=Filters(), limit=1)


@pytest.mark.parametrize("sparse", [True, False])
def test_similarity_uses_stored_vector_and_filters_before_limit(store, sparse):
    filters = Filters(genre_ids=[20], year_from=2020, year_to=2020, min_rating=8.0)
    hits = store.search_similar(1, sparse=sparse, filters=filters, limit=1)
    assert [hit.movie.movie_id for hit in hits] == [2]
    assert hits[0].score == pytest.approx(6.0 if sparse else 0.8)
    assert not store.search_similar(1, sparse=sparse, filters=Filters(year_from=2030), limit=2)
