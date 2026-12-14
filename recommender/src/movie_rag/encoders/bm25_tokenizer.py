import re

import snowballstemmer


class BM25Tokenizer:
    VERSION = "snowball-ru-en-v1"

    def tokenize(self, text: str) -> list[str]:
        words = re.findall(r"[a-z]+|[а-я]+|[0-9]+", text.lower().replace("ё", "е"))
        # Snowball stemmers have mutable state, so each call gets its own instances.
        russian = snowballstemmer.stemmer("russian")
        english = snowballstemmer.stemmer("english")
        tokens = []
        for word in words:
            if word.isdigit():
                tokens.append(word)
            elif word.isascii():
                tokens.append(english.stemWord(word))
            else:
                tokens.append(russian.stemWord(word))
        return tokens
