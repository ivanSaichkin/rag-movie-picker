"""Conservative cleanup of Russian requests for retrieval only."""

import re

_REQUEST = re.compile(
    r"(?:(?:по[см]оветуйте|посоветуй|подскажите|подскажи|порекомендуйте|подберите)"
    r"|(?:можете|можешь|можно)\s+(?:посоветовать|подсказать|порекомендовать)"
    r"|(?:я\s+)?(?:очень\s+)?(?:хочу|хочется|хотелось\s+бы)\s+(?:посмотреть|глянуть))\b",
    re.IGNORECASE,
)
_GREETING = re.compile(
    r"(?:привет(?:\s+пикабу)?|здравствуйте|добрый\s+(?:день|вечер)|доброго\s+времени\s+суток|пожалуйста)\b",
    re.IGNORECASE,
)
_FILLER = re.compile(
    r"(?:пожалуйста|мне|(?:фильм(?:ы|ов|оы)?|кино)(?![-/]|[,\s]+(?:и|или|фильм|кино)\b))\b",
    re.IGNORECASE,
)
_THANKS = re.compile(r"(?<=[.!?])\s+(?:заранее\s+)?спасибо[.!\s]*$", re.IGNORECASE)
_SEPARATORS = " \t\r\n,.!?:"


def _remove_intro(text: str) -> str:
    rest = text
    while greeting := _GREETING.match(rest):
        rest = rest[greeting.end() :].lstrip(_SEPARATORS)
    if not (request := _REQUEST.match(rest)):
        return text
    rest = rest[request.end() :].lstrip(_SEPARATORS)
    while filler := _FILLER.match(rest):
        rest = rest[filler.end() :].lstrip(_SEPARATORS)
    return rest


def prepare_query(query: str) -> str:
    """Keep ambiguous standalone titles intact and fall back to the validated input."""
    text = _remove_intro(query)
    if text == query:
        return query
    while (rest := _remove_intro(text)) != text:
        text = rest

    # A forum heading may be repeated as the first words of the request.
    heading, newline, body = text.partition("\n")
    if newline and heading and not any(char in heading for char in "«»\"“”„‘’'("):
        body = _remove_intro(body.lstrip())
        if re.match(re.escape(heading.strip()) + r"(?!\w)", body, re.IGNORECASE):
            text = body
        else:
            text = f"{heading}\n{body}".strip()
    text = _THANKS.sub("", text)
    return text if re.search(r"\w", text) else query
