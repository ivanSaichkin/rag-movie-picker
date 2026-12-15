import hashlib
from pathlib import Path
from unittest.mock import Mock

import pytest

from ablation_dev import NAMES, RAG, Filters, load_config, request, variant
from depth_dev import settings
from movie_eval.judge import digest
from score_ablation import cost


def test_approved_config_matches_measured_no_preparation_variant() -> None:
    approved = load_config(RAG / "config.ablation37.toml")
    base = load_config(RAG / "config.baseline.toml")
    assert approved == base.model_copy(update={"search": variant("no_preparation")})
    assert digest(approved.search.model_dump()) == "de9209382b17868995c124df8a38eb4e392aecbe553021f2bb7fd28b58507a06"


def test_ablation_changes_exactly_one_setting_from_trial06() -> None:
    expected = dict(
        dynamic=("min_candidates", 150),
        no_preparation=("query_preparer", False),
        no_genres=("genre_preferences", False),
        no_negation=("exclusions", False),
        no_examples=("movie_titles", False),
        equal_rrf=("rrf_bm25_weight", 1.0),
        no_rerank=("rerank", False),
        no_quality=("quality_weight", 0.0),
        no_popularity=("popularity_weight", 0.0),
        no_mood=("mood_weight", 0.0),
        raw_mood=("mood_standardize", False),
    )
    full = settings(variant("baseline"), "trial06", "wide").model_dump()
    assert variant("full").model_dump() == full
    assert set(NAMES) == {"baseline", "full", *expected}
    for name, (key, value) in expected.items():
        assert value != full[key]
        assert variant(name).model_dump() == full | {key: value}


@pytest.mark.parametrize("name", NAMES)
def test_query_stages_keep_filters_depth_and_rollback(name: str) -> None:
    from movie_rag.diagnostics import Diagnostics
    from movie_rag.models import Candidate, Genre, Movie
    from movie_rag.query import prepare_query
    from movie_rag.recommender import Recommender
    from movie_rag.retrieval import RetrievalResult

    search = variant(name)
    pipeline = Mock()
    pipeline.bind_examples = Mock(side_effect=lambda text: (pipeline, text))
    movies = [Movie(1, "A", genres=[Genre(27, "ужасы")]), Movie(2, "B", genres=[Genre(35, "комедия")])]
    pipeline.search.return_value = RetrievalResult([Candidate(m, bm25_rank=i) for i, m in enumerate(movies, 1)], "hybrid")
    rec = Recommender(pipeline, search, movie_count=75000, query_preparer=prepare_query if search.query_preparer else None)
    diag = Diagnostics()
    filters = Filters(year_from=2001)
    query = "Посоветуй комедию без ужасов"
    response = rec.recommend(request(query, filters), diagnostics=diag)
    text = query if name in {"baseline", "no_preparation"} else "комедию без ужасов"
    if name in {"baseline", "no_examples"}:
        pipeline.bind_examples.assert_not_called()
    else:
        pipeline.bind_examples.assert_called_once_with(text)
    excluded = name not in {"baseline", "no_negation"}
    depth = {"baseline": 30, "dynamic": 150}.get(name, 200)
    pipeline.search.assert_called_once_with(
        text.removesuffix(" без ужасов") if excluded else text, filters=filters, candidate_limit=depth, strategy="hybrid"
    )
    ids = [i.movie.movie_id for i in response.items]
    assert sorted(ids) == ([2] if excluded else [1, 2])
    if name == "baseline":
        assert ids == [1, 2]
    if name in {"baseline", "no_rerank"}:
        assert diag.ranking is None
    else:
        assert bool(diag.ranking.genre_groups) == (name != "no_genres")
        assert bool(diag.ranking.weights["exclusion"]) == excluded


def test_quality_and_popularity_are_independent_even_when_both_active(tmp_path: Path) -> None:
    from movie_rag.models import Candidate, Movie
    from movie_rag.ranking.ratings import rating_features

    path = tmp_path / "ratings.csv"
    path.write_bytes(b"vote_count,vote_average\n1000,7\n20,4\n")
    sha = hashlib.sha256(path.read_bytes()).hexdigest()
    pool = [Candidate(Movie(1, "A", rating=7, vote_count=1000))]
    full = rating_features(variant("full"), path, sha)
    for removed, kept in [("quality", "popularity"), ("popularity", "quality")]:
        reduced = rating_features(variant(f"no_{removed}"), path, sha)
        assert removed not in reduced
        active = full[kept]("хит", pool)
        assert active.weight > 0 and active.values[1] > 0
        assert reduced[kept]("хит", pool) == active


def test_profile_requires_identical_passes_and_peak_is_simultaneous() -> None:
    rows = [
        dict(ids=[1, 2], ms=i, status=200, warnings=[], strategy="hybrid", memory={"a": i, "b": 60 - i}, sample=i, age=0)
        for i in range(60)
    ]
    data = dict(threads=1, cpu=[0], rows=rows)
    expected = [[1, 2]] * 30
    result = cost(data, expected)
    assert (result["p95_ms"], result["peak_mib"], result["short"]) == (56, 60, 60)
    rows[-1]["ids"] = [2, 1]
    with pytest.raises(ValueError, match="identical"):
        cost(data, expected)
