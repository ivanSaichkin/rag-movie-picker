import math
from dataclasses import replace

import pytest

from movie_rag.encoders.base import SparseVector
from movie_rag.encoders.bm25 import BM25Encoder, BM25State
from movie_rag.encoders.bm25_tokenizer import BM25Tokenizer


@pytest.fixture
def state():
    return BM25State(BM25Tokenizer.VERSION, ["cat", "dog", "фильм"], [1, 2, 3], n=3, avgdl=2, k1=1.5, b=0.75)


def test_query_uses_idf_once_per_known_term(state):
    encoder = BM25Encoder(BM25Tokenizer(), state)
    query = encoder.encode_query("фильмы dogs CAT cats unknown")
    assert query.indices == [0, 1, 2]
    assert query.values == pytest.approx([math.log(1 + 2.5 / 1.5), math.log(1 + 1.5 / 2.5), math.log(1 + 0.5 / 3.5)])
    assert encoder.encode_query("unknown") == SparseVector([], [])


def test_document_tf_and_length_include_repetitions_and_unknown_tokens(state):
    encoder = BM25Encoder(BM25Tokenizer(), state)
    first, second, third = encoder.encode_documents(["dogs cat cats unknown", "unknown", "!!!"])
    # Длина документа 4 при avgdl=2, поэтому поправка к tf равна 2.625.
    assert first.indices == [0, 1]
    assert first.values == pytest.approx([5 / 4.625, 2.5 / 3.625])
    assert second == third == SparseVector([], [])
    assert encoder.encode_documents([]) == []


def test_rejects_incompatible_tokenizer(state):
    with pytest.raises(ValueError, match="tokenizer"):
        BM25Encoder(BM25Tokenizer(), replace(state, tokenizer="ascii-lower-v1"))
