import json
import math
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock, patch

from judge_rankings import collect, evaluate
from movie_eval.client import RecommenderClient, pb
from movie_eval.judge import MODEL, CodexJudge, Verdict, VerdictCache, pair_data


def snapshot(ids, query="поезд", strategy="hybrid"):
    return {
        "catalog": {"genres": [{"id": 1, "name": "Drama"}]},
        "requests": [
            {
                "query_id": "q1",
                "query": query,
                "requested_strategy": strategy,
                "strategy_used": strategy,
                "filters": {"genre_ids": []},
                "requested_k": 5,
                "status": "OK",
                "mode": "retrieval_only",
                "items": [
                    {
                        "movie_id": i,
                        "title": str(i),
                        "overview": "описание",
                        "rating": 6.0,
                        "year": 2022,
                        "genre_ids": [1],
                        "reason": "not for judge",
                    }
                    for i in ids
                ],
            }
        ],
    }


class JudgeTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.judge = Mock(model=MODEL, version="v1", side_effect=lambda pair: Verdict(pair["movie"]["movie_id"] % 4, "основание"))
        self.cache = VerdictCache(self.db, self.judge)

    def test_ignores_existing_labels_and_disables_generation(self):
        client = Mock()
        client.catalog.return_value = {"available_strategies": ["hybrid"]}
        client.recommend.return_value = snapshot([1])["requests"][0]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "cases.jsonl"
            path.write_text(json.dumps({"query_id": "q1", "query": "A", "relevant_movies": [{"movie_id": 1, "relevance": 3}]}))
            collect(client, path, "hybrid", 1, 0)
        self.assertTrue(client.disable_llm)
        self.assertEqual(client.recommend.call_args.args[0].judgments, ())
        self.assertEqual(client.recommend.call_args.args[2], 5)
        self.assertFalse(client.recommend.call_args.kwargs["generate"])

    def test_collect_to_score_and_strategy_fallback(self):
        genre = pb.Genre(id=1, name="Drama")
        with tempfile.TemporaryDirectory() as directory, patch("movie_eval.client.rpc.RagServiceStub") as stub:
            client = RecommenderClient("localhost:0", 1)
            self.addCleanup(client.close)
            stub.return_value.GetCatalog.return_value = pb.Catalog(available_strategies=["hybrid"], genres=[genre])
            response = pb.RecommendResponse(
                mode="retrieval_only",
                strategy_used="hybrid",
                items=[pb.Recommendation(movie=pb.Movie(movie_id=2, title="Train", genres=[genre]))],
            )
            stub.return_value.Recommend.return_value = response
            path = Path(directory) / "cases.jsonl"
            path.write_text('{"query_id":"q1","query":"train","filters":{"genre_ids":[1]}}', encoding="utf-8")
            run = collect(client, path, "hybrid", 1, 0)
            request = stub.return_value.Recommend.call_args.args[0]
            self.assertTrue(request.disable_llm)
            self.assertFalse(request.generate_explanations)
            self.assertEqual(request.limit, 5)
            self.assertEqual(list(request.filters.genre_ids), [1])
            evaluate({"run": run}, self.cache, 1)
            self.assertEqual(self.judge.call_args.args[0]["filters"], {"genres": ["Drama"]})
            response.strategy_used = "bm25"
            with self.assertRaisesRegex(ValueError, "degraded"):
                collect(client, path, "hybrid", 1, 0)

    def test_independent_payload_and_shared_pool(self):
        report = evaluate({"a": snapshot([1, 2]), "b": snapshot([3, 2], "поезд", "bm25")}, self.cache, 3)
        self.assertEqual(self.judge.call_count, 3)
        first = self.judge.call_args_list[0].args[0]
        self.assertEqual(set(first), {"query", "filters", "movie"})
        self.assertEqual(first["movie"]["genres"], ["Drama"])
        self.assertNotIn("reason", first["movie"])
        self.assertEqual(report["scores"]["a"]["precision_at_5"], 1 / 5)
        self.assertEqual(report["scores"]["b"]["precision_at_5"], 2 / 5)
        expected = (1 + 3 / math.log2(3)) / (7 + 3 / math.log2(3) + 1 / 2)
        self.assertAlmostEqual(report["scores"]["a"]["ndcg_at_5"], expected)

    def test_empty_and_duplicate_positions(self):
        scores = evaluate({"empty": snapshot([]), "dupe": snapshot([3, 3, 2])}, self.cache, 2)["scores"]
        self.assertEqual(scores["empty"]["ndcg_at_5"], 0)
        self.assertEqual(scores["empty"]["precision_at_5"], 0)
        self.assertEqual(scores["dupe"]["precision_at_5"], 0.4)
        self.assertAlmostEqual(scores["dupe"]["ndcg_at_5"], (7 + 3 / 2) / (7 + 3 / math.log2(3)))
        self.assertEqual(self.cache.calls, 2)

    def test_ideal_uses_only_top_five_of_current_union(self):
        evaluate({"history": snapshot([7])}, self.cache, 1)
        runs = {"a": snapshot([1, 2, 3, 4, 5]), "b": snapshot([6, 2, 3])}
        scores = evaluate(runs, VerdictCache(self.db, self.judge), 6)["scores"]
        ideal = 7 + 3 / math.log2(3) + 3 / 2 + 1 / math.log2(5) + 1 / math.log2(6)
        self.assertAlmostEqual(scores["b"]["ndcg_at_5"], (3 + 3 / math.log2(3) + 7 / 2) / ideal)

    def test_resume_after_budget_and_reuse_across_runs(self):
        runs = {"run": snapshot([1, 2, 3])}
        with self.assertRaisesRegex(ValueError, "2 unjudged"):
            evaluate(runs, self.cache, 1)
        second = VerdictCache(self.db, self.judge)
        report = evaluate(runs, second, 2)
        self.assertEqual((second.calls, second.hits), (2, 1))
        self.assertEqual(evaluate(runs, VerdictCache(self.db, self.judge), 0), report)
        self.assertEqual(self.judge.call_count, 3)

    def test_cache_depends_on_content_and_version_not_position(self):
        evaluate({"a": snapshot([1, 2])}, self.cache, 2)
        changed = snapshot([2, 1], strategy="transformer")
        changed["requests"][0]["query_id"] = "different"
        evaluate({"b": changed}, self.cache, 2)
        self.assertEqual(self.cache.hits, 2)
        changed["requests"][0]["items"][0]["overview"] = "new card"
        evaluate({"b": changed}, self.cache, 3)
        self.assertEqual(self.cache.calls, 3)
        changed["requests"][0]["filters"]["year_from"] = 1980
        evaluate({"b": changed}, self.cache, 5)
        self.assertEqual(self.cache.calls, 5)
        self.judge.version = "v2"
        evaluate({"b": changed}, self.cache, 7)
        self.assertEqual(self.cache.calls, 7)
        evaluate({"c": snapshot([2], query="new query")}, self.cache, 8)
        self.assertEqual(self.cache.calls, 8)

    def test_rejects_mismatched_runs_before_calling_agent(self):
        with self.assertRaisesRegex(ValueError, "same non-empty query set"):
            evaluate({"old": snapshot([1]), "new": snapshot([2], query="new query")}, self.cache, 2)
        self.judge.assert_not_called()

    def test_model_prompt_and_schema_change_protocol_version(self):
        version = CodexJudge().version
        self.assertNotEqual(version, CodexJudge(model="another-model").version)
        with patch("movie_eval.judge.PROMPT", "updated instructions"):
            self.assertNotEqual(version, CodexJudge().version)
        with patch("movie_eval.judge.SCHEMA") as schema:
            schema.read_text.return_value = '{"type":"object"}'
            self.assertNotEqual(version, CodexJudge().version)

    def test_generated_snapshot_rejected_before_grading(self):
        run = snapshot([1])
        run["requests"][0]["generate_explanations"] = True
        with self.assertRaisesRegex(ValueError, "without LLM"):
            evaluate({"a": run}, self.cache, 1)
        self.judge.assert_not_called()

    def test_violation_is_reported_before_calling_agent(self):
        run = snapshot([1])
        run["requests"][0]["filters"]["min_rating"] = 8.0
        with self.assertRaisesRegex(ValueError, "filter violation"):
            evaluate({"a": run}, self.cache, 1)
        self.judge.assert_not_called()

    def test_real_cache_can_be_reopened_after_process_restart(self):
        run = {"a": snapshot([0, 1, 2, 3])}
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "verdicts.sqlite3"
            with closing(sqlite3.connect(path)) as db:
                first = evaluate(run, VerdictCache(db, self.judge), 4)
            with closing(sqlite3.connect(path)) as db:
                replay = evaluate(run, VerdictCache(db, self.judge), 0)
        self.assertEqual(first, replay)
        self.assertEqual(self.judge.call_count, 4)

    def test_rejects_invalid_verdict(self):
        for value in (True, 4, -1, None, 1.5, "2"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                Verdict.parse(json.dumps({"relevance": value, "reason": "ok"}))
        for text in ("{}", '{"relevance":3,"reason":" "}', "invalid"):
            with self.assertRaises(ValueError):
                Verdict.parse(text)

    def test_restart_after_failure_preserves_only_completed_pairs(self):
        runs = {"a": snapshot([1, 2])}
        self.judge.side_effect = [Verdict(1, "partial"), RuntimeError("timeout"), Verdict(2, "match")]
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "verdicts.sqlite3"
            with closing(sqlite3.connect(path)) as db:
                with self.assertRaisesRegex(RuntimeError, "timeout"):
                    evaluate(runs, VerdictCache(db, self.judge), 2)
            with closing(sqlite3.connect(path)) as db:
                with self.assertRaisesRegex(ValueError, "1 unjudged"):
                    evaluate(runs, VerdictCache(db, self.judge), 0)
                resumed = VerdictCache(db, self.judge)
                report = evaluate(runs, resumed, 1)
            self.assertEqual((resumed.calls, resumed.hits), (1, 1))
            self.assertEqual(report["scores"]["a"]["precision_at_5"], 0.2)
            self.assertEqual(self.judge.call_count, 3)

    @patch("movie_eval.judge.shutil.which", return_value="codex")
    @patch("movie_eval.judge.subprocess.run")
    def test_separate_ephemeral_sessions(self, run, which):
        def reply(command, **kwargs):
            self.assertIn("--ephemeral", command)
            self.assertIn("read-only", command)
            self.assertNotIn("resume", command)
            Path(command[command.index("--output-last-message") + 1]).write_text('{"relevance":2,"reason":"ok"}')
            return Mock(returncode=0, stdout=b"")

        run.side_effect = reply
        judge = CodexJudge()
        req = snapshot([1, 2])["requests"][0]
        for movie in req["items"]:
            judge(pair_data(req, movie, {1: "Drama"}))
        a, b = run.call_args_list
        self.assertNotEqual(a.kwargs["cwd"], b.kwargs["cwd"])
        self.assertNotIn(b'"movie_id":1', b.kwargs["input"])
        self.assertNotIn(b'"movie_id":2', a.kwargs["input"])
