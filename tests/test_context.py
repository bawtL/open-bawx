"""Tests for session context assembly — the EI waking up."""
import sys
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.context import session_start
from core.config import load_config

CONFIG = load_config()


def test_session_start_returns_structure():
    result = session_start(CONFIG, person_id=1)
    assert "person" in result
    assert result["person"] == "John"
    assert "briefing_date" in result
    assert "recent_conversations" in result
    assert "identity" in result
    assert "key_observations" in result["identity"]
    assert "relationship" in result["identity"]
    assert "own_recent_thoughts" in result
    assert result["topic_context"] is None  # no hint given


def test_session_start_with_topic_hint():
    result = session_start(CONFIG, person_id=1, topic_hint="Aegis architecture")
    assert result["topic_context"] is not None
    assert len(result["topic_context"]) > 0
    assert "similarity" in result["topic_context"][0]


def test_recent_conversations_have_expected_fields():
    result = session_start(CONFIG, person_id=1)
    if result["recent_conversations"]:
        conv = result["recent_conversations"][0]
        assert "date" in conv
        assert "abstract" in conv
        assert "source" in conv


def test_identity_observations_are_bounded():
    """Context assembly should return a bounded set, not all 866 observations."""
    result = session_start(CONFIG, person_id=1)
    obs = result["identity"]["key_observations"]
    assert len(obs) <= CONFIG["defaults"]["context_observations_limit"]
    if obs:
        assert "title" in obs[0]
        assert "body" in obs[0]
        assert "confidence" in obs[0]


def test_own_recent_thoughts_graceful_without_journal():
    """Should return empty list when journal table doesn't exist yet."""
    result = session_start(CONFIG, person_id=1)
    assert isinstance(result["own_recent_thoughts"], list)
