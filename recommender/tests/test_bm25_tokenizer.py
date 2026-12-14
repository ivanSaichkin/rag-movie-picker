import pytest

from movie_rag.encoders.bm25_tokenizer import BM25Tokenizer


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("ЁЛКИ, елка и ФИЛЬМЫ", ["елк", "елк", "и", "фильм"]),
        ("The MOVIES: running!", ["the", "movi", "run"]),
        ("ФильмMOVIES007-космонавты", ["фильм", "movi", "007", "космонавт"]),
        ("café_42.5", ["caf", "42", "5"]),
        ("", []),
        ("— 🎬! 東京", []),
    ],
)
def test_tokenize(text, expected):
    assert BM25Tokenizer().tokenize(text) == expected
