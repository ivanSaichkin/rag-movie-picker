from dataclasses import dataclass
from typing import Protocol

type DenseVector = list[float]


@dataclass
class SparseVector:
    indices: list[int]
    values: list[float]


class TextEncoder[VectorT](Protocol):
    def encode_query(self, text: str) -> VectorT: ...

    def encode_documents(self, texts: list[str]) -> list[VectorT]: ...
