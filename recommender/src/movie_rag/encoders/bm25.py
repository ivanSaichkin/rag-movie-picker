import math
from collections import Counter
from dataclasses import dataclass
from typing import Self

from movie_rag.encoders.base import SparseVector, TextEncoder
from movie_rag.encoders.bm25_tokenizer import BM25Tokenizer


@dataclass
class BM25State:
    """BM25 statistics from the index manifest. A term's position in vocabulary is its vector coordinate and its index in df."""

    tokenizer: str
    vocabulary: list[str]
    df: list[int]
    n: int
    avgdl: float
    k1: float
    b: float

    @classmethod
    def fit(cls, tokenizer: BM25Tokenizer, texts: list[str], *, k1: float, b: float) -> Self:
        frequencies: Counter[str] = Counter()
        length = 0
        for text in texts:
            tokens = tokenizer.tokenize(text)
            frequencies.update(set(tokens))
            length += len(tokens)
        if not length:
            raise ValueError("BM25 needs at least one token")
        terms = sorted(frequencies)
        return cls(tokenizer.VERSION, terms, [frequencies[term] for term in terms], len(texts), length / len(texts), k1, b)


class BM25Encoder(TextEncoder[SparseVector]):
    def __init__(self, tokenizer: BM25Tokenizer, state: BM25State) -> None:
        if state.tokenizer != tokenizer.VERSION:
            raise ValueError(f"Index tokenizer {state.tokenizer!r} does not match {tokenizer.VERSION!r}")

        if not (0 < state.avgdl < math.inf and 0 < state.k1 < math.inf and 0 <= state.b <= 1):
            raise ValueError("Invalid length normalization parameters in BM25 state")

        if len(state.df) != len(state.vocabulary) or any(not 1 <= df <= state.n for df in state.df):
            raise ValueError("Invalid document frequencies in BM25 state")

        self._tokenizer = tokenizer
        self._state = state
        self._term_ids = {term: index for index, term in enumerate(state.vocabulary)}

        if not self._term_ids or len(self._term_ids) != len(state.vocabulary):
            raise ValueError("BM25 vocabulary must contain unique terms")

        self._idf = [math.log(1 + (state.n - df + 0.5) / (df + 0.5)) for df in state.df]

    def encode_query(self, text: str) -> SparseVector:
        tokens = self._tokenizer.tokenize(text)
        indices = sorted({self._term_ids[term] for term in tokens if term in self._term_ids})
        return SparseVector(indices, [self._idf[index] for index in indices])

    def encode_documents(self, texts: list[str]) -> list[SparseVector]:
        return [self._encode_document(text) for text in texts]

    def _encode_document(self, text: str) -> SparseVector:
        tokens = self._tokenizer.tokenize(text)
        frequencies = Counter(self._term_ids[term] for term in tokens if term in self._term_ids)
        state = self._state
        length_penalty = state.k1 * (1 - state.b + state.b * len(tokens) / state.avgdl)
        indices = sorted(frequencies)
        values = []
        for index in indices:
            tf = frequencies[index]
            values.append(tf * (state.k1 + 1) / (tf + length_penalty))
        return SparseVector(indices, values)
