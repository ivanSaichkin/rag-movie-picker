import json
import math
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from test_judge import snapshot

from movie_eval.judge import Verdict, VerdictCache
from tune_dev import DEV, MANUAL, dev_groups, experiment, main


def replay(weights: dict[str, float]) -> dict:
    if weights == MANUAL:
        return snapshot([4, 5, 6, 1, 2])
    if weights["quality"] > 0.5:
        return snapshot([3])
    return snapshot([4])


class TuneTests(unittest.TestCase):
    def setUp(self) -> None:
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        grades = [0, 2, 2, 3, 0, 0, 0]
        self.judge = Mock(version="fixed", side_effect=lambda p: Verdict(grades[p["movie"]["movie_id"]], "fixture"))
        self.cache = VerdictCache(self.db, self.judge)

    @patch("grpc.insecure_channel", side_effect=AssertionError("no retrieval"))
    @patch("subprocess.run", side_effect=AssertionError("no external judge"))
    def test_shared_ideal_pareto_and_repeat(self, process: Mock, channel: Mock) -> None:
        report = experiment(replay, {"q1": "legacy"}, self.cache, 6, trials=8)
        self.assertEqual(report["pairs"], 6)
        self.assertEqual(report["max_possible_hits"], 3)
        self.assertEqual(self.judge.call_count, 6)
        results = report["results"]
        manual = results["manual"]
        self.assertEqual(manual["weights"], MANUAL)
        self.assertEqual(manual["precision_at_5"], 0.4)
        ideal = 7 + 3 / math.log2(3) + 3 / math.log2(4)
        self.assertAlmostEqual(manual["ndcg_at_5"], (3 / math.log2(5) + 3 / math.log2(6)) / ideal)
        front = set(report["front"])
        self.assertIn("manual", front)
        self.assertGreater(len(front), 1)
        self.assertLess(len(front), len(results))
        for name, row in results.items():
            if name == "manual":
                continue
            if row["weights"]["quality"] > 0.5:
                self.assertIn(name, front)
                self.assertEqual(row["precision_at_5"], 0.2)
                self.assertAlmostEqual(row["subsets"]["legacy"]["ndcg_at_5"], 7 / ideal)
            else:
                self.assertNotIn(name, front)
        cached = VerdictCache(self.db, self.judge)
        self.assertEqual(experiment(replay, {"q1": "legacy"}, cached, 0, trials=8), report)
        self.assertEqual((cached.hits, cached.calls), (6, 0))
        process.assert_not_called()
        channel.assert_not_called()

    def test_missing_pairs_stop_scoring_and_resume(self) -> None:
        with self.assertRaisesRegex(ValueError, "unjudged"):
            experiment(replay, {"q1": "legacy"}, self.cache, 2, trials=8)
        cached = VerdictCache(self.db, self.judge)
        experiment(replay, {"q1": "legacy"}, cached, 4, trials=8)
        self.assertEqual((cached.hits, cached.calls), (2, 4))

    def test_wrong_query_never_reaches_judge(self) -> None:
        with self.assertRaisesRegex(ValueError, "development queries"):
            experiment(replay, {"expected": "legacy"}, self.cache, 10, trials=1)
        self.judge.assert_not_called()

    @patch("sys.argv", ["tune_dev.py"])
    def test_cli_only_reads_dev_and_defaults_to_cache_only(self) -> None:
        dev = DEV.read_bytes()
        self.assertEqual(DEV.name, "dev.jsonl")
        rows = [json.loads(line) for line in dev.splitlines()]
        pool = SimpleNamespace(search=SimpleNamespace(**{k + "_weight": v for k, v in MANUAL.items()}))
        data = snapshot([1])
        data["requests"] = [dict(data["requests"][0], query_id=r["query_id"], query=r["query"]) for r in rows]
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(Path, "read_bytes", autospec=True, return_value=dev) as reads,
            patch("tune_dev.load", return_value=pool),
            patch("tune_dev.export", return_value=data),
            patch("tune_dev.DEFAULT_CACHE", ":memory:"),
            patch("tune_dev.OUTPUT", Path(directory) / "report.json"),
            patch("tune_dev.CodexJudge.__call__", side_effect=AssertionError("unexpected judge call")),
            patch("sys.stderr") as stderr,
            self.assertRaises(SystemExit),
        ):
            main()
        reads.assert_called_once_with(DEV)
        self.assertIn("30 unjudged", str(stderr.write.call_args_list))

    def test_mixed_split_rejected(self) -> None:
        rows = [dict(query_id=str(i), group="legacy", split="dev") for i in range(30)]
        rows[-1]["split"] = "holdout"
        path = Mock()
        path.read_bytes.return_value = b"\n".join(json.dumps(r).encode() for r in rows)
        with self.assertRaisesRegex(ValueError, "30 distinct dev"):
            dev_groups(path)

    @patch("sys.argv", ["tune_dev.py", "--split", "holdout"])
    @patch("sys.stderr")
    def test_no_final_split_option(self, stderr: Mock) -> None:
        with self.assertRaises(SystemExit) as raised:
            main()
        self.assertEqual(raised.exception.code, 2)
