import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from validate_split import ROOT, validate


class SplitTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.dev = self.read("dev")
        self.holdout = self.read("holdout")
        self.pool = (ROOT / "pool.txt").read_text(encoding="utf-8").splitlines()

    @staticmethod
    def read(name: str) -> list[dict]:
        return [json.loads(line) for line in (ROOT / f"{name}.jsonl").read_text(encoding="utf-8").splitlines()]

    def check_error(self, message: str) -> None:
        for name, rows in (("dev", self.dev), ("holdout", self.holdout)):
            (self.root / f"{name}.jsonl").write_text(
                "\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n", encoding="utf-8"
            )
        (self.root / "pool.txt").write_text("\n".join(self.pool) + "\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, message):
            validate(self.root)

    def test_current_inputs(self) -> None:
        validate()

    def test_size(self) -> None:
        self.dev.pop()
        self.check_error("expected 30")

    def test_wrong_group(self) -> None:
        self.holdout[0]["group"] = "targeted"
        self.check_error("holdout mismatch")

    def test_swapped_files_same_sizes(self) -> None:
        self.dev[-1], self.holdout[0] = self.holdout[0], self.dev[-1]
        self.check_error("synthetic mismatch")

    def test_duplicate_id(self) -> None:
        self.holdout[-1]["query_id"] = self.dev[0]["query_id"]
        self.check_error("duplicate ID")

    def test_duplicate_text(self) -> None:
        self.holdout[-1]["query"] = "  " + self.dev[0]["query"].upper() + "!!!"
        self.check_error("duplicate text")

    def test_duplicate_post(self) -> None:
        self.holdout[-1]["post_url"] = self.dev[0]["post_url"]
        self.check_error("reused post")

    def test_excluded_post(self) -> None:
        self.holdout[6]["post_url"] = "https://www.reddit.com/r/rusAskReddit/comments/1v0z7t5/"
        self.check_error("draw mismatch: R07")

    def test_changed_text(self) -> None:
        self.holdout[6]["query"] += "?"
        self.check_error("checksum mismatch")

    def test_draw_order(self) -> None:
        self.pool.reverse()
        self.check_error("draw mismatch")

    def test_changed_legacy(self) -> None:
        self.dev[0]["query"] += "?"
        self.check_error("legacy mismatch")

    def test_missing_filters(self) -> None:
        del self.dev[-1]["filters"]
        self.check_error("filters")

    def test_paraphrase_flag(self) -> None:
        self.holdout[-1]["paraphrased"] = 1
        self.check_error("paraphrase")

    def test_unexpected_data(self) -> None:
        self.dev[0]["user_id"] = "example"
        self.check_error("user_id")
