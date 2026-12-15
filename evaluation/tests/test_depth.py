from unittest.mock import patch

import pytest

from depth_dev import POLICIES, RAG, SIZES, SearchSettings, settings
from score_depth import front, p95, proxies, top_five


def test_pareto_preserves_ties_and_removes_weakly_dominated_points() -> None:
    scores = {
        k: dict(precision_at_5=p, ndcg_at_5=n)
        for k, p, n in [("a", 0.4, 0.5), ("b", 0.4, 0.5), ("c", 0.3, 0.6), ("d", 0.3, 0.5), ("e", 0.4, 0.1)]
    }
    assert front(scores) == ["a", "b", "c"]
    assert p95(list(range(60, 0, -1))) == 57


def test_depth_presets_are_valid_and_preserve_trial_weights() -> None:
    for name in POLICIES:
        a, b = [settings(SearchSettings(), trial, name) for trial in ("trial06", "trial64")]
        assert (a.rrf_bm25_weight, b.rrf_bm25_weight) == (1.02, 1.03)
        assert a.max_candidates >= max(SIZES)
        assert a.rerank and a.genre_preferences and a.movie_titles and a.exclusions and a.query_preparer


def test_only_first_five_go_to_judge_but_tail_is_checked() -> None:
    q = dict(query_id="q", query="q", filters={"genre_ids": []})
    items = [dict(movie_id=i, title="x", genre_ids=[], year=None, rating=None) for i in range(1, 8)]
    signals = [dict(genre=None, penalty=0, both=False)] * 5 + [
        dict(genre=0.5, penalty=1, both=True),
        dict(genre=None, penalty=0, both=False),
    ]
    rows = [dict(**q, requested_k=10, depth=20, items=items, signals=signals)]
    with patch("score_depth.cases", return_value=[q]):
        assert top_five(dict(requests=rows), 10, 20)["requests"][0]["items"] == items[:5]
        assert proxies(rows, 5) == dict(count=2, genre_count=1, genre=0.5, penalized=0.5, both=0.5)
        items[-1] = items[0]
        with pytest.raises(ValueError, match="Invalid list"):
            top_five(dict(requests=rows), 10, 20)


def test_prepared_config_matches_wide_trial_and_disables_generation() -> None:
    from movie_rag.config import load_config

    baseline = load_config(RAG / "config.baseline.toml")
    selected = load_config(RAG / "config.depth36.toml")
    assert selected.search == settings(baseline.search, "trial06", "wide")
    assert not selected.llm.enabled and selected.transformer.local_only
    assert selected.index_config() == baseline.index_config()
