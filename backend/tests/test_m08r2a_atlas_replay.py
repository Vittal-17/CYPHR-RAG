"""Paired replay checks and an optional disposable Atlas Local integration."""

import asyncio
import os

import pytest

from tests.evals.adapters import ATLAS_URI
from tests.evals.m08r2a_atlas_replay import atlas_mock, compare_pair, offline_replay


def test_only_paired_prompts_have_an_answer_and_scope_must_match():
    record = {"searches": [{"filter": {"doc_id": {"$nin": ["b", "a"]}}, "limit": 6}],
              "query_vectors": [{"vector_sha256": "synthetic"}], "entity": None,
              "prompt_sha256": "same", "answer": {"state": "answer"}}
    replay = {**record, "searches": [{"filter": {"doc_id": {"$nin": ["a", "b"]}}, "limit": 6}]}
    assert compare_pair(record, replay)
    assert not compare_pair(record, {**replay, "prompt_sha256": "different"})
    with pytest.raises(ValueError, match="changed scope"):
        compare_pair(record, {**replay, "searches": [{"filter": {}, "limit": 6}]})


@pytest.mark.skipif(os.environ.get("M03_ATLAS_LOCAL_URI") != ATLAS_URI,
                    reason="Requires disposable loopback Atlas fixture")
def test_sealed_atlas_study_replays_offline_with_no_provider_requests(tmp_path, monkeypatch):
    directory = tmp_path / "atlas"
    result = asyncio.run(atlas_mock(directory))
    assert result["engine"]["indexed_chunks"] == 24
    assert result["mock_requests"] == 148 and result["external_inference_requests"] == 0
    def forbidden(*args, **kwargs):
        pytest.fail("Offline replay attempted provider transport")
    monkeypatch.setattr("httpx.AsyncClient", forbidden)
    replay = asyncio.run(offline_replay(directory))
    assert replay["external_inference_requests"] == 0
    assert replay["paired_case_arms"] + len(replay["unpaired_case_arms"]) == 72
    assert replay["vectors"] == result["vectors"]
    assert all(case["key"] == other["key"] for case, other in zip(result["cases"], replay["cases"], strict=True))
    (directory / "001.response.json").write_text("{}")
    with pytest.raises(ValueError, match="Cached response hash mismatch"):
        asyncio.run(offline_replay(directory))
