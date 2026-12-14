"""Offline checks for the development and holdout inputs."""

import hashlib
import json
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path

V1_SHA256 = "07d52a0e8fc1feab7c7eaa58032d40ab86691922b67f76cdb4ef06f9239e13c9"
ROOT = Path(__file__).resolve().parent
LEGACY = ROOT.parent / "real_requests_ru" / "queries.jsonl"


@dataclass(frozen=True)
class Request:
    query_id: str
    split: str
    group: str
    source: str
    post_url: str | None
    paraphrased: bool
    query: str
    filters: dict[str, object]


def read_requests(path: Path) -> list[Request]:
    rows = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        try:
            row = Request(**json.loads(line))
            if not isinstance(row.paraphrased, bool) or row.filters != {}:
                raise ValueError("invalid paraphrase flag or filters")
            if not isinstance(row.query, str) or not isinstance(row.query_id, str):
                raise ValueError("invalid query or ID")
            rows.append(row)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{path.name}:{number}: {exc}") from exc
    return rows


def shuffled_posts(pool: list[str]) -> list[str]:
    if len(set(pool)) != 18 or len(pool) != 18 or not all(re.fullmatch("[a-z0-9]+", post) for post in pool):
        raise ValueError("expected 18 distinct Reddit IDs")
    posts = pool.copy()
    state = 20261215
    for i in range(len(posts) - 1, 0, -1):
        state = (1664525 * state + 1013904223) % (2**32)
        j = (i + 1) * state // (2**32)
        posts[i], posts[j] = posts[j], posts[i]
    return posts


def check_unique(rows: list[Request]) -> None:
    ids = set()
    texts = {}
    for row in rows:
        if row.query_id in ids:
            raise ValueError(f"duplicate ID: {row.query_id}")
        ids.add(row.query_id)
        text = unicodedata.normalize("NFKC", row.query).casefold().replace("ё", "е")
        key = "".join(c for c in text if c.isalnum())
        if not key or key in texts:
            raise ValueError(f"empty or duplicate text: {row.query_id}, {texts.get(key)}")
        texts[key] = row.query_id


def validate(root: Path = ROOT) -> None:
    dev = read_requests(root / "dev.jsonl")
    holdout = read_requests(root / "holdout.jsonl")
    if len(dev) != 30 or len(holdout) != 20:
        raise ValueError("expected 30 dev and 20 holdout requests")
    check_unique(dev + holdout)
    pool = (root / "pool.txt").read_text(encoding="utf-8").splitlines()
    draw = shuffled_posts(pool)
    # Replace the near-duplicate about rewatching with the first reserve.
    if draw[6] != "1v0z7t5" or draw[10] != "1r5ru9h":
        raise ValueError("random draw mismatch: R07 reserve")
    draw[6] = draw[10]
    legacy = [json.loads(line) for line in LEGACY.read_text(encoding="utf-8").splitlines()]
    if len(legacy) != 20:
        raise ValueError("expected 20 legacy requests")
    used = set()
    for row, original in zip(dev[:20], legacy, strict=True):
        qid = original["query_id"]
        source, post = qid.split("_", 1)
        if row != Request(qid, "dev", "legacy", source, original["post_url"], False, original["query"], original["filters"]):
            raise ValueError(f"legacy mismatch: {qid}")
        if source == "reddit":
            used.add(post)
    if used.intersection(pool):
        raise ValueError("legacy post in random pool")
    for i, row in enumerate(dev[20:], 1):
        if row != Request(f"S{i:02}", "dev", "synthetic", "synthetic", None, False, row.query, {}):
            raise ValueError(f"synthetic mismatch: {row.query_id}")
    for i, row in enumerate(holdout):
        prefix, group = ("R", "random") if i < 10 else ("T", "targeted")
        qid = f"{prefix}{i % 10 + 1:02}"
        if row != Request(qid, "holdout", group, "reddit", row.post_url, True, row.query, {}):
            raise ValueError(f"holdout mismatch: {qid}")
        match = re.fullmatch(r"https://www\.reddit\.com/r/[A-Za-z0-9_]+/comments/([a-z0-9]+)/", str(row.post_url))
        if not match or match[1] in used:
            raise ValueError(f"invalid or reused post: {qid}")
        used.add(match[1])
        if i < 10 and match[1] != draw[i]:
            raise ValueError(f"random draw mismatch: {qid}")

    digest = hashlib.sha256()
    for name in ("dev.jsonl", "holdout.jsonl", "pool.txt"):
        digest.update((root / name).read_text(encoding="utf-8").encode("utf-8"))
    if digest.hexdigest() != V1_SHA256:
        raise ValueError("v1 checksum mismatch")


if __name__ == "__main__":
    validate()
    print("OK: dev 20 + 10, holdout 10 + 10")
