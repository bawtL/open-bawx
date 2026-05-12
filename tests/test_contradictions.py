"""Tests for contradiction detection."""
import sys
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.config import load_config

CONFIG = load_config()


class TestEmbedObservation:
    """Integration tests — require DB + Voyage API."""

    def test_embed_existing_observation(self):
        from core.contradictions import embed_observation
        result = embed_observation(CONFIG, 1)
        assert result is not None
        assert result["observation_id"] == 1
        assert result["dimensions"] == 1024

    def test_embed_nonexistent_returns_none(self):
        from core.contradictions import embed_observation
        result = embed_observation(CONFIG, 999999)
        assert result is None

    def test_embed_idempotent(self):
        from core.contradictions import embed_observation
        r1 = embed_observation(CONFIG, 1)
        r2 = embed_observation(CONFIG, 1)
        assert r1 is not None
        assert r2 is not None
        assert r2.get("already_embedded", False) is True


class TestBatchEmbedObservations:
    def test_batch_embed(self):
        from core.contradictions import batch_embed_observations
        result = batch_embed_observations(CONFIG, limit=5)
        assert result["embedded"] <= 5
        assert "skipped" in result


class TestFindCandidates:
    def test_finds_similar_observations(self):
        from core.contradictions import find_candidates, batch_embed_observations
        # Ensure some observations are embedded first
        batch_embed_observations(CONFIG, limit=20)
        candidates = find_candidates(CONFIG, 1)
        assert isinstance(candidates, list)
        for c in candidates:
            assert "observation_id" in c
            assert "similarity" in c
            assert c["similarity"] >= 0.7

    def test_no_candidates_for_nonexistent(self):
        from core.contradictions import find_candidates
        candidates = find_candidates(CONFIG, 999999)
        assert candidates == []


class TestClassifyPair:
    def test_classify_returns_structure(self):
        from core.contradictions import classify_pair
        result = classify_pair(CONFIG, 1, 2)
        if result is not None:
            assert "relationship" in result
            assert result["relationship"] in (
                "contradicting", "superseding", "evolving", "supporting", "neutral"
            )
            assert "confidence" in result
            assert 0.0 <= result["confidence"] <= 1.0
            assert "reasoning" in result


class TestDetectForObservation:
    def test_detect_returns_results(self):
        from core.contradictions import detect_for_observation, batch_embed_observations
        batch_embed_observations(CONFIG, limit=20)
        result = detect_for_observation(CONFIG, 1)
        assert "observation_id" in result
        assert "candidates_found" in result
        assert "classified" in result
        assert isinstance(result["pairs"], list)


class TestBatchDetect:
    def test_batch_detect(self):
        from core.contradictions import batch_detect
        result = batch_detect(CONFIG, limit=5)
        assert "processed" in result
        assert "total_pairs" in result
        assert result["processed"] <= 5


class TestResolution:
    def test_get_unresolved(self):
        from core.contradictions import get_unresolved
        results = get_unresolved(CONFIG, limit=10)
        assert isinstance(results, list)
        for r in results:
            assert "id" in r
            assert "status" in r

    def test_auto_resolve(self):
        from core.contradictions import auto_resolve
        result = auto_resolve(CONFIG)
        assert "resolved" in result
        assert "dismissed" in result

    def test_resolve_contradiction(self):
        from core.contradictions import get_unresolved, resolve_contradiction
        unresolved = get_unresolved(CONFIG, limit=1)
        if unresolved:
            c = unresolved[0]
            result = resolve_contradiction(CONFIG, c["id"], "Manually resolved for testing")
            assert result["status"] == "resolved"
