"""Smoke tests for migrated search tools."""
import sys
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.search import memory_search, identity_recall, memory_context
from core.config import load_config

CONFIG = load_config()


def test_memory_search_returns_results():
    results = memory_search(CONFIG, query="knowledge pipeline architecture")
    assert isinstance(results, list)
    assert len(results) > 0
    assert "segment_id" in results[0]
    assert "similarity" in results[0]


def test_identity_recall_returns_person():
    result = identity_recall(CONFIG, person_id=1, observation_type="preference")
    assert result["person"] == "John"
    assert result["observation_count"] > 0


def test_memory_context_returns_briefing():
    ctx = memory_context(CONFIG, topic="Aegis architecture")
    assert ctx["topic"] == "Aegis architecture"
    assert ctx["stats"]["total_matching_segments"] > 0
