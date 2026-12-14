from dataclasses import dataclass
from typing import Protocol

from movie_rag.encoders.base import DenseVector, SparseVector
from movie_rag.models import Filters, Movie, SearchHit


class MovieReader(Protocol):
    def get_movie(self, movie_id: int) -> Movie | None:
        """Return the catalog card, or None if the ID is absent."""
        ...


class SearchStore(Protocol):
    """Search a single index branch.

    Apply filters before selecting up to limit movies. Return hits in descending
    order of the branch score, or an empty list if no movies match. Each movie_id
    appears at most once per branch. A movie can appear in both branches.
    """

    def search_sparse(self, vector: SparseVector, *, filters: Filters, limit: int) -> list[SearchHit]: ...

    def search_dense(self, vector: DenseVector, *, filters: Filters, limit: int) -> list[SearchHit]: ...

    def search_similar(self, movie_id: int, *, sparse: bool, filters: Filters, limit: int) -> list[SearchHit]:
        """Use the named vector of an existing point in this index."""
        ...


@dataclass
class IndexPoint:
    movie: Movie
    sparse: SparseVector | None
    dense: DenseVector | None


class IndexWriter(Protocol):
    def exists(self) -> bool: ...
    def create(self, *, sparse: bool, dimension: int | None) -> None: ...
    def upsert(self, points: list[IndexPoint], index_id: str) -> None: ...
    def verify(self, *, sparse: bool, dimension: int | None, index_id: str, count: int) -> None: ...
