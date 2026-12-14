import pytest

from movie_rag.encoders.bm25 import BM25State
from movie_rag.encoders.bm25_tokenizer import BM25Tokenizer


def test_bilingual_document_frequency():
    state = BM25State.fit(BM25Tokenizer(), ["фильмы Dogs dog", "фильм"], k1=1.5, b=0.75)
    assert state.vocabulary == ["dog", "фильм"]
    assert state.df == [1, 2]
    assert state.n == 2 and state.avgdl == 2


@pytest.mark.parametrize("texts", [[], ["..."]])
def test_empty_corpus(texts):
    with pytest.raises(ValueError):
        BM25State.fit(BM25Tokenizer(), texts, k1=1.5, b=0.75)
