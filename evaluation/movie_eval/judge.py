"""One isolated Codex session per unseen query and movie."""

import hashlib
import json
import shutil
import sqlite3
import subprocess
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Protocol

ROOT = Path(__file__).resolve().parent
PROMPT = (ROOT / "judge_prompt.txt").read_text(encoding="utf-8").strip()
SCHEMA = ROOT / "verdict.schema.json"
MODEL = "gpt-6.2-sol"
EFFORT = "low"
THRESHOLD = 2
K = 5


def canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def digest(value: object) -> str:
    return hashlib.sha256(canonical(value).encode()).hexdigest()


@dataclass(frozen=True)
class Verdict:
    relevance: int
    reason: str

    @classmethod
    def parse(cls, raw: str) -> "Verdict":
        obj = json.loads(raw)
        if not isinstance(obj, dict) or set(obj) != {"relevance", "reason"}:
            raise ValueError("Unexpected verdict schema")
        grade, reason = obj["relevance"], obj["reason"]
        if type(grade) is not int or not 0 <= grade <= 3:
            raise ValueError("Expected an integer grade between 0 and 3")
        if not isinstance(reason, str) or not reason.strip() or len(reason) > 1000:
            raise ValueError("Missing or excessive justification")
        return cls(grade, reason.strip())


def pair_data(request: dict, movie: dict, genres: dict[int, str]) -> dict:
    def names(ids: list[int]) -> list[str]:
        return [genres[i] for i in sorted(set(ids))]

    filters = dict(request["filters"])
    filters["genres"] = names(filters.pop("genre_ids", []))
    card = {key: movie[key] for key in ("movie_id", "title", "year", "overview", "rating")}
    card["genres"] = names(movie["genre_ids"])
    return {"query": request["query"].strip(), "filters": filters, "movie": card}


class Judge(Protocol):
    model: str
    version: str

    def __call__(self, pair: dict) -> Verdict: ...


class CodexJudge:
    def __init__(self, model: str = MODEL) -> None:
        self.model = model
        self.version = digest([model, EFFORT, PROMPT, json.loads(SCHEMA.read_text(encoding="utf-8"))])
        self.tokens = {"input_tokens": 0, "cached_input_tokens": 0, "output_tokens": 0}

    def __call__(self, pair: dict) -> Verdict:
        binary = shutil.which("codex")
        if not binary:
            raise RuntimeError("Install Codex CLI and sign in with ChatGPT")
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "verdict.json"
            command = [
                binary,
                "exec",
                "--ephemeral",
                "--ignore-user-config",
                "--skip-git-repo-check",
                "--sandbox",
                "read-only",
                "--model",
                self.model,
                "-c",
                f'model_reasoning_effort="{EFFORT}"',
                "--output-schema",
                str(SCHEMA),
                "--output-last-message",
                str(output),
                "--json",
                "-",
            ]
            result = subprocess.run(
                command,
                cwd=directory,
                input=(PROMPT + "\n\n" + canonical(pair)).encode(),
                capture_output=True,
                timeout=100,
                check=False,
            )
            events = [json.loads(line) for line in result.stdout.decode("utf-8").splitlines() if line.startswith("{")]
            if result.returncode or not output.is_file():
                errors = [e.get("message", "") for e in events if e.get("type") == "error"]
                raise RuntimeError(errors[-1] if errors else result.stderr.decode("utf-8", "replace")[-500:])
            for event in events:
                if event["type"] == "turn.completed":
                    for key in self.tokens:
                        self.tokens[key] += event["usage"].get(key, 0)
            return Verdict.parse(output.read_text(encoding="utf-8"))


class VerdictCache:
    def __init__(self, connection: sqlite3.Connection, judge: Judge) -> None:
        self.db = connection
        self.judge = judge
        self.db.execute("CREATE TABLE IF NOT EXISTS verdicts (key TEXT PRIMARY KEY, verdict TEXT NOT NULL)")
        self.hits = 0
        self.calls = 0

    def evaluate(self, pair: dict, max_new: int) -> Verdict | None:
        key = digest([self.judge.version, pair])
        row = self.db.execute("SELECT verdict FROM verdicts WHERE key=?", (key,)).fetchone()
        if row:
            self.hits += 1
            return Verdict.parse(row[0])
        if self.calls >= max_new:
            return None
        self.calls += 1
        verdict = self.judge(pair)
        with self.db:
            self.db.execute("INSERT INTO verdicts VALUES (?,?)", (key, canonical(asdict(verdict))))
        return verdict
