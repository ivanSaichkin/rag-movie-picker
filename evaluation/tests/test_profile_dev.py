import json
import unittest

from movie_eval.judge import digest
from profile_dev import DEV_SHA, ROUTE, attach_times, mib, read_cases, summarize, verify


class ProfileTests(unittest.TestCase):
    def test_dev_only(self):
        cases = read_cases()
        self.assertEqual(len(cases), 30)
        self.assertEqual({case["split"] for case in cases}, {"dev"})
        self.assertTrue(all(not case["filters"] for case in cases))

    def test_log_join_uses_id_and_route(self):
        rows = [{"request_id": "measured"}]
        event = dict(path=ROUTE, request_id="measured", duration_ms=123, status=200)
        ignored = [
            dict(event, request_id="warmup"),
            dict(event, path="/health"),
            dict(event, status=429),
        ]
        logs = "\n".join(map(json.dumps, ignored))
        with self.assertRaises(ValueError):
            attach_times(rows, logs)
        attach_times(rows, logs + "\n" + json.dumps(event))
        self.assertEqual(rows[0]["go_ms"], 123)

    def test_peak_is_maximum_of_sums_and_p95_is_nearest_rank(self):
        rows = [dict(go_ms=i, ids=list(range(5)), strategy="hybrid") for i in range(20, 0, -1)]
        rows[0].update(ids=[], strategy="bm25")
        rows[1].update(strategy="transformer")
        samples = [{"mib": {"a": 1, "b": 3}}, {"mib": {"a": 4, "b": 1}}]
        self.assertEqual(
            summarize(rows, samples),
            dict(requests=20, go_p95_ms=19, short=1, single_branch=2, sampled_peak_mib=5),
        )

    def test_docker_memory_units(self):
        self.assertEqual(mib("1.5GiB / 8GiB"), 1536)
        self.assertEqual(mib("512KiB / 8GiB"), 0.5)
        self.assertEqual(mib("12MiB / 8GiB"), 12)
        self.assertEqual(mib("0B / 8GiB"), 0)
        with self.assertRaises(ValueError):
            mib("--")

    def test_verify_links_both_passes_and_detects_order_changes(self):
        snapshot = {"requests": [{"query_id": "q", "items": [{"movie_id": 1}, {"movie_id": 2}]}]}
        rows = [
            dict(query_id="q", request_id="a", go_ms=2, ids=[1, 2], strategy="hybrid"),
            dict(query_id="q", request_id="b", go_ms=4, ids=[2, 1], strategy="hybrid"),
        ]
        memory = [{"mib": {"python": 3}}]
        profile = dict(
            snapshot=digest(snapshot), dev_sha256=DEV_SHA, requests=rows, memory=memory, summary=summarize(rows, memory)
        )
        self.assertEqual(verify(snapshot, profile)["different_rankings"], 1)
        with self.assertRaises(ValueError):
            verify(snapshot, dict(profile, summary={}))
        with self.assertRaises(ValueError):
            verify(snapshot, dict(profile, requests=rows[:1]))
        with self.assertRaises(ValueError):
            verify(snapshot, dict(profile, snapshot="other"))
