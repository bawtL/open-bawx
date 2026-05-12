"""Tests for cross-segment concept linking."""
import sys
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.concepts import concept_timeline, concept_map
from core.config import load_config

CONFIG = load_config()


def test_concept_timeline_returns_chronological_mentions():
    result = concept_timeline(CONFIG, concept="sovereignty")
    assert result["concept"] == "sovereignty"
    assert result["total_mentions"] > 0
    assert len(result["timeline"]) > 0
    assert len(result["date_range"]) == 2

    # Verify chronological order
    dates = [m["date"] for m in result["timeline"]]
    assert dates == sorted(dates), "Timeline should be chronologically ordered"


def test_concept_timeline_includes_variations():
    result = concept_timeline(CONFIG, concept="sovereignty")
    # Should find variations like 'ai sovereignty', 'data sovereignty', etc.
    assert len(result["variations"]) > 1


def test_concept_timeline_has_segment_context():
    result = concept_timeline(CONFIG, concept="sovereignty")
    if result["timeline"]:
        mention = result["timeline"][0]
        assert "topic" in mention
        assert "date" in mention
        assert "relevance" in mention
        assert "abstract" in mention


def test_concept_timeline_empty_for_unknown():
    result = concept_timeline(CONFIG, concept="xyznonexistent123")
    assert result["total_mentions"] == 0
    assert result["timeline"] == []
    assert result["date_range"] == []


def test_concept_map_returns_top_concepts():
    result = concept_map(CONFIG, min_mentions=10)
    assert result["total_concepts"] > 0
    assert len(result["concepts"]) > 0

    # Top concepts should have high mention counts
    top = result["concepts"][0]
    assert top["mentions"] >= 10
    assert "first_seen" in top
    assert "last_seen" in top
    assert "avg_relevance" in top


def test_concept_map_respects_min_mentions():
    result_high = concept_map(CONFIG, min_mentions=20)
    result_low = concept_map(CONFIG, min_mentions=5)
    assert result_low["total_concepts"] >= result_high["total_concepts"]
