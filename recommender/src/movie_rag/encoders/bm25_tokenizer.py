import re
from functools import lru_cache

import snowballstemmer


class BM25Tokenizer:
    VERSION = "snowball-ru-en-v1"

    def tokenize(self, text: str) -> list[str]:
        words = re.findall(r"[a-z]+|[а-я]+|[0-9]+", text.lower().replace("ё", "е"))
        return [_stem(word) for word in words]


@lru_cache(maxsize=200_000)
def _stem(word: str) -> str:
    if word.isdigit():
        return word
    # Cache only immutable results. Snowball instances keep mutable state.
    language = "english" if word.isascii() else "russian"
    return snowballstemmer.stemmer(language).stemWord(word)
