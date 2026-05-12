"""Tests for importance scoring."""
import math
import pytest
import sys
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.scoring import (
    calc_recency,
    calc_emotional,
    calc_learning_value,
    calc_composite,
)


class TestRecencyDecay:
    def test_today_scores_high(self):
        score = calc_recency(days_ago=0, decay_lambda=0.01, floor=0.1)
        assert score == 1.0

    def test_old_memory_decays(self):
        score = calc_recency(days_ago=100, decay_lambda=0.01, floor=0.1)
        assert 0.3 < score < 0.5  # e^(-1) approx 0.37

    def test_very_old_hits_floor(self):
        score = calc_recency(days_ago=1000, decay_lambda=0.01, floor=0.1)
        assert score == 0.1

    def test_floor_is_respected(self):
        score = calc_recency(days_ago=99999, decay_lambda=0.5, floor=0.1)
        assert score == 0.1


class TestEmotionalIntensity:
    def test_neutral_content(self):
        score = calc_emotional("We discussed the database schema options.")
        assert score < 0.3

    def test_conflict_content(self):
        score = calc_emotional("I disagreed strongly with the approach. This contradicts what we established.")
        assert score > 0.5

    def test_breakthrough_content(self):
        score = calc_emotional("This was a genuine realization that changed how I understand the architecture.")
        assert score > 0.5

    def test_trust_content(self):
        score = calc_emotional("John grants Claude ownership of its own memory. This represents deep trust.")
        assert score > 0.5


class TestLearningValue:
    def test_procedural_content(self):
        score = calc_learning_value("Ran the ingestion script with default parameters.")
        assert score < 0.3

    def test_decision_content(self):
        score = calc_learning_value("Decided to use API-first architecture with MCP wrapper.")
        assert score > 0.5

    def test_insight_content(self):
        score = calc_learning_value("The chronicle replaces the need for a separate personality matrix.")
        assert score > 0.5


class TestComposite:
    def test_all_high(self):
        factors = {
            "recency": 1.0, "emotional": 1.0, "usage": 1.0,
            "relationship": 1.0, "learning": 1.0,
        }
        weights = {
            "recency": 0.25, "emotional": 0.25, "usage": 0.20,
            "relationship": 0.15, "learning": 0.15,
        }
        assert calc_composite(factors, weights) == 1.0

    def test_all_zero(self):
        factors = {k: 0.0 for k in ["recency", "emotional", "usage", "relationship", "learning"]}
        weights = {"recency": 0.25, "emotional": 0.25, "usage": 0.20, "relationship": 0.15, "learning": 0.15}
        assert calc_composite(factors, weights) == 0.0

    def test_weights_applied(self):
        factors = {"recency": 1.0, "emotional": 0.0, "usage": 0.0, "relationship": 0.0, "learning": 0.0}
        weights = {"recency": 0.25, "emotional": 0.25, "usage": 0.20, "relationship": 0.15, "learning": 0.15}
        assert calc_composite(factors, weights) == pytest.approx(0.25)


# ---------------------------------------------------------------------------
# Integration tests — require DB connection
# ---------------------------------------------------------------------------
from core.config import load_config

CONFIG = load_config()


class TestGetSegmentTextAndDate:
    def test_existing_segment(self):
        from core.scoring import _get_segment_text_and_date
        from core.db import get_connection
        conn = get_connection(CONFIG)
        try:
            result = _get_segment_text_and_date(conn, 1)
            assert result is not None
            assert "text" in result
            assert "created_at" in result
            assert len(result["text"]) > 0
        finally:
            conn.close()

    def test_nonexistent_segment(self):
        from core.scoring import _get_segment_text_and_date
        from core.db import get_connection
        conn = get_connection(CONFIG)
        try:
            result = _get_segment_text_and_date(conn, 999999)
            assert result is None
        finally:
            conn.close()


class TestGetObservationTextAndDate:
    def test_existing_observation(self):
        from core.scoring import _get_observation_text_and_date
        from core.db import get_connection
        conn = get_connection(CONFIG)
        try:
            result = _get_observation_text_and_date(conn, 1)
            assert result is not None
            assert "text" in result
            assert "created_at" in result
        finally:
            conn.close()

    def test_nonexistent_observation(self):
        from core.scoring import _get_observation_text_and_date
        from core.db import get_connection
        conn = get_connection(CONFIG)
        try:
            result = _get_observation_text_and_date(conn, 999999)
            assert result is None
        finally:
            conn.close()


class TestCalcRelationshipScore:
    def test_segment_with_links(self):
        from core.scoring import _calc_relationship_score
        from core.db import get_connection
        conn = get_connection(CONFIG)
        try:
            score = _calc_relationship_score(conn, "segment", 1)
            assert 0.0 <= score <= 1.0
        finally:
            conn.close()

    def test_observation_with_links(self):
        from core.scoring import _calc_relationship_score
        from core.db import get_connection
        conn = get_connection(CONFIG)
        try:
            score = _calc_relationship_score(conn, "observation", 1)
            assert 0.0 <= score <= 1.0
        finally:
            conn.close()

    def test_nonexistent_entity(self):
        from core.scoring import _calc_relationship_score
        from core.db import get_connection
        conn = get_connection(CONFIG)
        try:
            score = _calc_relationship_score(conn, "segment", 999999)
            assert score == 0.0
        finally:
            conn.close()


class TestCalcUsageScore:
    def test_no_record(self):
        from core.scoring import _calc_usage_score
        from core.db import get_connection
        conn = get_connection(CONFIG)
        try:
            score = _calc_usage_score(conn, "segment", 999999)
            assert score == 0.0
        finally:
            conn.close()


class TestScoreEntity:
    """Integration tests — require DB connection."""

    def test_score_segment(self):
        from core.scoring import score_entity
        result = score_entity(CONFIG, "segment", 1)
        assert "total_score" in result
        assert 0.0 <= result["total_score"] <= 1.0
        assert "factors" in result
        assert all(k in result["factors"] for k in
                   ["recency", "emotional", "usage", "relationship", "learning"])

    def test_score_observation(self):
        from core.scoring import score_entity
        result = score_entity(CONFIG, "observation", 1)
        assert "total_score" in result
        assert 0.0 <= result["total_score"] <= 1.0

    def test_score_nonexistent_returns_none(self):
        from core.scoring import score_entity
        result = score_entity(CONFIG, "segment", 999999)
        assert result is None

    def test_score_persists_to_db(self):
        """Verify score_entity actually writes to the DB."""
        from core.scoring import score_entity
        from core.db import get_connection
        result = score_entity(CONFIG, "segment", 1)
        assert result is not None
        conn = get_connection(CONFIG)
        try:
            cur = conn.cursor()
            cur.execute(
                "SELECT total_score FROM memory.importance_scores "
                "WHERE entity_type = %s AND entity_id = %s",
                ("segment", 1),
            )
            row = cur.fetchone()
            assert row is not None
            assert abs(row[0] - result["total_score"]) < 0.0001
            cur.close()
        finally:
            conn.close()


class TestBatchScore:
    def test_batch_score_segments(self):
        from core.scoring import batch_score
        result = batch_score(CONFIG, "segment", limit=5)
        assert result["scored"] <= 5
        assert result["entity_type"] == "segment"

    def test_batch_score_observations(self):
        from core.scoring import batch_score
        result = batch_score(CONFIG, "observation", limit=5)
        assert result["scored"] <= 5
        assert result["entity_type"] == "observation"


class TestUpdateAccess:
    def test_update_access_increments(self):
        from core.scoring import score_entity, update_access
        from core.db import get_connection
        # Ensure entity is scored first
        score_entity(CONFIG, "segment", 1)
        # Get current access count
        conn = get_connection(CONFIG)
        try:
            cur = conn.cursor()
            cur.execute(
                "SELECT access_count FROM memory.importance_scores "
                "WHERE entity_type = %s AND entity_id = %s",
                ("segment", 1),
            )
            before = cur.fetchone()[0]
            cur.close()
        finally:
            conn.close()
        # Increment
        update_access(CONFIG, "segment", [1])
        # Check after
        conn = get_connection(CONFIG)
        try:
            cur = conn.cursor()
            cur.execute(
                "SELECT access_count FROM memory.importance_scores "
                "WHERE entity_type = %s AND entity_id = %s",
                ("segment", 1),
            )
            after = cur.fetchone()[0]
            cur.close()
        finally:
            conn.close()
        assert after == before + 1


class TestGetOverview:
    def test_get_overview(self):
        from core.scoring import score_entity, get_overview
        # Ensure at least one scored entity
        score_entity(CONFIG, "segment", 1)
        results = get_overview(CONFIG, "segment", limit=5)
        assert isinstance(results, list)
        assert len(results) >= 1
        assert "entity_id" in results[0]
        assert "total_score" in results[0]
