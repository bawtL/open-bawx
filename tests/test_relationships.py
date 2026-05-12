"""Tests for relationship memory manager."""
import sys
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.config import load_config
from core.db import get_connection

CONFIG = load_config()


class TestRelationshipSummary:
    def test_returns_dimensions(self):
        from core.relationships import relationship_summary
        result = relationship_summary(CONFIG, person_id=1)
        assert "dimensions" in result
        assert "person_id" in result
        assert result["person_id"] == 1
        assert isinstance(result["dimensions"], dict)
        assert len(result["dimensions"]) > 0

    def test_dimensions_have_entries(self):
        from core.relationships import relationship_summary
        result = relationship_summary(CONFIG, person_id=1)
        assert "trust" in result["dimensions"]
        entries = result["dimensions"]["trust"]
        assert len(entries) > 0
        first = entries[0]
        assert "id" in first
        assert "title" in first
        assert "confidence" in first
        assert "versions" in first

    def test_privacy_filtering(self):
        from core.relationships import relationship_summary
        public = relationship_summary(CONFIG, person_id=1, max_tier=0)
        broader = relationship_summary(CONFIG, person_id=1, max_tier=2)
        assert public["total_active"] <= broader["total_active"]

    def test_nonexistent_person(self):
        from core.relationships import relationship_summary
        result = relationship_summary(CONFIG, person_id=999999)
        assert result["total_active"] == 0
        assert result["dimensions"] == {}

    def test_version_count_reflects_superseded_chain(self):
        """Verify version counter counts the full superseded chain depth."""
        from core.relationships import relationship_summary

        # Get a person that exists
        conn = get_connection(CONFIG)
        cur = conn.cursor()
        try:
            cur.execute(
                "SELECT id FROM identity.people LIMIT 1"
            )
            row = cur.fetchone()
            if row is None:
                import unittest
                raise unittest.SkipTest("No people in DB")
            person_id = row[0]

            # Get one active relationship for this person
            cur.execute(
                """SELECT id, person_id, dimension, title, body, privacy_tier
                   FROM identity.relationships
                   WHERE person_id = %s AND status = 'active'
                   LIMIT 1""",
                (person_id,)
            )
            rel = cur.fetchone()
            if rel is None:
                import unittest
                raise unittest.SkipTest("No active relationships in DB")
            rel_id, p_id, dim, title, body, tier = rel

            # Insert a superseded predecessor
            cur.execute(
                """INSERT INTO identity.relationships
                   (person_id, dimension, title, body, status, superseded_by, privacy_tier)
                   VALUES (%s, %s, %s, %s, 'superseded', %s, %s)
                   RETURNING id""",
                (p_id, dim, title + " (old)", body, rel_id, tier)
            )
            inserted_id = cur.fetchone()[0]
            conn.commit()
        finally:
            cur.close()
            conn.close()

        try:
            result = relationship_summary(CONFIG, person_id)
            # Find the active relationship in the result
            found = None
            for entries in result["dimensions"].values():
                for e in entries:
                    if e["id"] == rel_id:
                        found = e
                        break
            assert found is not None, "Active relationship not found in summary"
            assert found["versions"] == 2, f"Expected versions=2 with one superseded predecessor, got {found['versions']}"
        finally:
            # Clean up the inserted row
            conn2 = get_connection(CONFIG)
            cur2 = conn2.cursor()
            try:
                cur2.execute("DELETE FROM identity.relationships WHERE id = %s", (inserted_id,))
                conn2.commit()
            finally:
                cur2.close()
                conn2.close()


class TestRelationshipTimeline:
    def setup_method(self):
        from core.config import load_config
        self.config = load_config()
        self.person_id = 1

    def test_timeline_returns_list(self):
        """relationship_timeline returns a list."""
        from core.relationships import relationship_timeline
        result = relationship_timeline(self.config, self.person_id)
        assert isinstance(result, list)

    def test_timeline_active_relationships_included(self):
        """Active relationships appear in timeline."""
        from core.relationships import relationship_timeline
        result = relationship_timeline(self.config, self.person_id)
        if not result:
            import pytest
            pytest.skip("No relationships in DB")
        statuses = {e["status"] for e in result}
        assert "active" in statuses

    def test_timeline_entry_has_required_fields(self):
        """Each timeline entry has all required fields."""
        from core.relationships import relationship_timeline
        result = relationship_timeline(self.config, self.person_id)
        if not result:
            import pytest
            pytest.skip("No relationships in DB")
        entry = result[0]
        for field in ("id", "dimension", "title", "body", "confidence",
                      "status", "first_observed", "last_reinforced", "superseded_by"):
            assert field in entry, f"Missing field: {field}"

    def test_timeline_dimension_filter(self):
        """Dimension filter restricts results."""
        from core.relationships import relationship_timeline
        all_results = relationship_timeline(self.config, self.person_id)
        if not all_results:
            import pytest
            pytest.skip("No relationships in DB")
        first_dim = all_results[0]["dimension"]
        filtered = relationship_timeline(self.config, self.person_id, dimension=first_dim)
        dims_in_filtered = {e["dimension"] for e in filtered}
        assert dims_in_filtered == {first_dim}

    def test_timeline_no_evidence_by_default(self):
        """evidence key absent when include_evidence=False."""
        from core.relationships import relationship_timeline
        result = relationship_timeline(self.config, self.person_id)
        if not result:
            import pytest
            pytest.skip("No relationships in DB")
        for entry in result:
            assert entry["evidence"] is None

    def test_timeline_evidence_key_present_when_requested(self):
        """evidence key present (list) when include_evidence=True."""
        from core.relationships import relationship_timeline
        result = relationship_timeline(self.config, self.person_id, include_evidence=True)
        if not result:
            import pytest
            pytest.skip("No relationships in DB")
        for entry in result:
            assert "evidence" in entry
            assert isinstance(entry["evidence"], list)

    def test_timeline_nonexistent_person(self):
        """Non-existent person returns empty list."""
        from core.relationships import relationship_timeline
        result = relationship_timeline(self.config, person_id=999999)
        assert result == []

    def test_timeline_superseded_chain_ordered(self):
        """Superseded predecessors appear before their active successor (oldest first)."""
        from core.relationships import relationship_timeline
        from core.db import get_connection

        conn = get_connection(self.config)
        cur = None
        inserted_id = None
        rel_id = None
        dim = None
        try:
            cur = conn.cursor()
            cur.execute(
                """SELECT id, person_id, dimension, title, body, privacy_tier
                   FROM identity.relationships
                   WHERE person_id = %s AND status = 'active'
                   LIMIT 1""",
                (self.person_id,)
            )
            rel = cur.fetchone()
            if rel is None:
                import pytest
                pytest.skip("No active relationships")
            rel_id, p_id, dim, title, body, tier = rel
            cur.execute(
                """INSERT INTO identity.relationships
                   (person_id, dimension, title, body, status, superseded_by, privacy_tier,
                    first_observed)
                   VALUES (%s, %s, %s, %s, 'superseded', %s, %s,
                           NOW() - INTERVAL '1 year')
                   RETURNING id""",
                (p_id, dim, title + " (old)", body, rel_id, tier)
            )
            inserted_id = cur.fetchone()[0]
            conn.commit()
        finally:
            if cur is not None:
                cur.close()
            conn.close()

        try:
            result = relationship_timeline(self.config, self.person_id, dimension=dim)
            ids_in_result = [e["id"] for e in result]
            assert inserted_id in ids_in_result, "Superseded predecessor should appear in timeline"
            pred_idx = ids_in_result.index(inserted_id)
            active_idx = ids_in_result.index(rel_id)
            assert pred_idx < active_idx, "Predecessor should appear before active"
        finally:
            conn2 = get_connection(self.config)
            cur2 = None
            try:
                cur2 = conn2.cursor()
                cur2.execute("DELETE FROM identity.relationships WHERE id = %s", (inserted_id,))
                conn2.commit()
            finally:
                if cur2 is not None:
                    cur2.close()
                conn2.close()


import unittest


def get_connection_for_tests(config):
    from core.db import get_connection
    return get_connection(config)


class TestUpdateRelationship(unittest.TestCase):
    """Tests for update_relationship()."""

    def setUp(self):
        import os
        from core.config import load_config
        from core.db import get_connection
        self.config = load_config()
        conn = get_connection(self.config)
        cur = None
        try:
            cur = conn.cursor()
            cur.execute("SELECT id FROM identity.people LIMIT 1")
            row = cur.fetchone()
            if row is None:
                self.skipTest("No people in DB")
            self.person_id = row[0]
            cur.execute(
                """SELECT id FROM identity.relationships
                   WHERE person_id = %s AND status = 'active' LIMIT 1""",
                (self.person_id,)
            )
            row = cur.fetchone()
            if row is None:
                self.skipTest("No active relationships")
            self.base_rel_id = row[0]
        finally:
            if cur is not None:
                cur.close()
            conn.close()

        self.created_ids = []  # track IDs created by tests for cleanup

    def tearDown(self):
        from core.db import get_connection
        if not self.created_ids:
            return
        conn = get_connection(self.config)
        cur = None
        try:
            cur = conn.cursor()
            # Restore the base relationship to active if it was superseded
            cur.execute(
                """UPDATE identity.relationships
                   SET status = 'active', superseded_by = NULL
                   WHERE id = %s""",
                (self.base_rel_id,)
            )
            # Null out superseded_by references first to avoid FK violations on delete
            for rid in self.created_ids:
                cur.execute(
                    "UPDATE identity.relationships SET superseded_by = NULL WHERE id = %s",
                    (rid,)
                )
            # Delete created rows (new versions)
            for rid in self.created_ids:
                cur.execute(
                    "DELETE FROM identity.relationship_evidence WHERE relationship_id = %s",
                    (rid,)
                )
                cur.execute("DELETE FROM identity.relationships WHERE id = %s", (rid,))
            conn.commit()
        finally:
            if cur is not None:
                cur.close()
            conn.close()

    def test_returns_expected_keys(self):
        from core.relationships import update_relationship
        result = update_relationship(
            self.config, self.base_rel_id,
            new_body="Updated body text", new_confidence=0.8,
            evidence_segments=[], reason="Test update"
        )
        self.created_ids.append(result["new_id"])
        self.assertIn("new_id", result)
        self.assertIn("superseded_id", result)
        self.assertIn("chain_depth", result)
        self.assertIn("dimension", result)
        self.assertIn("reason", result)

    def test_old_row_superseded(self):
        from core.relationships import update_relationship
        from core.db import get_connection
        result = update_relationship(
            self.config, self.base_rel_id,
            new_body="Updated body", new_confidence=0.75,
            evidence_segments=[], reason="Evolution test"
        )
        self.created_ids.append(result["new_id"])
        conn = get_connection(self.config)
        cur = None
        try:
            cur = conn.cursor()
            cur.execute(
                "SELECT status, superseded_by FROM identity.relationships WHERE id = %s",
                (self.base_rel_id,)
            )
            row = cur.fetchone()
        finally:
            if cur is not None:
                cur.close()
            conn.close()
        self.assertEqual(row[0], "superseded")
        self.assertEqual(row[1], result["new_id"])

    def test_new_row_is_active(self):
        from core.relationships import update_relationship
        from core.db import get_connection
        result = update_relationship(
            self.config, self.base_rel_id,
            new_body="New active body", new_confidence=0.9,
            evidence_segments=[], reason="Activation test"
        )
        self.created_ids.append(result["new_id"])
        conn = get_connection(self.config)
        cur = None
        try:
            cur = conn.cursor()
            cur.execute(
                "SELECT status FROM identity.relationships WHERE id = %s",
                (result["new_id"],)
            )
            row = cur.fetchone()
        finally:
            if cur is not None:
                cur.close()
            conn.close()
        self.assertEqual(row[0], "active")

    def test_invalid_id_raises(self):
        from core.relationships import update_relationship
        with self.assertRaises(ValueError):
            update_relationship(
                self.config, 999999999,
                new_body="x", new_confidence=0.5,
                evidence_segments=[], reason="bad"
            )

    def test_chain_depth_increments(self):
        from core.relationships import update_relationship
        result1 = update_relationship(
            self.config, self.base_rel_id,
            new_body="Version 2", new_confidence=0.7,
            evidence_segments=[], reason="First update"
        )
        self.created_ids.append(result1["new_id"])
        self.assertEqual(result1["chain_depth"], 2)

        result2 = update_relationship(
            self.config, result1["new_id"],
            new_body="Version 3", new_confidence=0.8,
            evidence_segments=[], reason="Second update"
        )
        self.created_ids.append(result2["new_id"])
        self.assertEqual(result2["chain_depth"], 3)


class TestBackfillTimestamps(unittest.TestCase):
    def setUp(self):
        from core.config import load_config
        self.config = load_config()

    def test_dry_run_returns_dict(self):
        from core.relationships import _backfill_timestamps
        result = _backfill_timestamps(self.config, dry_run=True)
        self.assertIn("updated", result)
        self.assertIn("skipped_no_evidence", result)
        self.assertIn("dry_run", result)
        self.assertTrue(result["dry_run"])

    def test_dry_run_counts_are_non_negative(self):
        from core.relationships import _backfill_timestamps
        result = _backfill_timestamps(self.config, dry_run=True)
        self.assertGreaterEqual(result["updated"], 0)
        self.assertGreaterEqual(result["skipped_no_evidence"], 0)

    def test_dry_run_counts_sum_to_active_total(self):
        """updated + skipped_no_evidence == total active relationships."""
        from core.relationships import _backfill_timestamps
        from core.db import get_connection
        result = _backfill_timestamps(self.config, dry_run=True)

        conn = get_connection(self.config)
        cur = None
        try:
            cur = conn.cursor()
            cur.execute(
                "SELECT COUNT(*) FROM identity.relationships WHERE status = 'active'"
            )
            total_active = cur.fetchone()[0]
        finally:
            if cur is not None:
                cur.close()
            conn.close()

        self.assertEqual(
            result["updated"] + result["skipped_no_evidence"],
            total_active,
            "updated + skipped_no_evidence should equal total active relationships",
        )

    def test_dry_run_does_not_mutate(self):
        """dry_run=True should not change any timestamps."""
        from core.relationships import _backfill_timestamps
        from core.db import get_connection

        conn = get_connection(self.config)
        cur = None
        try:
            cur = conn.cursor()
            cur.execute(
                """SELECT id, first_observed, last_reinforced
                   FROM identity.relationships WHERE status='active' LIMIT 5"""
            )
            before = cur.fetchall()
        finally:
            if cur is not None:
                cur.close()
            conn.close()

        _backfill_timestamps(self.config, dry_run=True)

        conn2 = get_connection(self.config)
        cur2 = None
        try:
            cur2 = conn2.cursor()
            cur2.execute(
                """SELECT id, first_observed, last_reinforced
                   FROM identity.relationships WHERE status='active' LIMIT 5"""
            )
            after = cur2.fetchall()
        finally:
            if cur2 is not None:
                cur2.close()
            conn2.close()

        self.assertEqual(before, after)


class TestCalibrateRelationships(unittest.TestCase):
    def setUp(self):
        import os
        from core.config import load_config
        self.config = load_config()
        api_key = os.environ.get("ANTHROPIC_API_KEY")
        if not api_key:
            self.skipTest("ANTHROPIC_API_KEY not set")

    def test_dry_run_returns_expected_keys(self):
        """dry_run=True should return the right structure without mutating."""
        from core.relationships import calibrate_relationships
        result = calibrate_relationships(self.config, dry_run=True)
        expected_keys = {
            "duplicates_found", "duplicates_superseded",
            "confidence_updated", "timestamps_backfilled",
            "dimension_summary", "dry_run"
        }
        self.assertEqual(set(result.keys()), expected_keys)
        self.assertTrue(result["dry_run"])

    def test_dry_run_does_not_supersede(self):
        """dry_run=True should not change relationship statuses."""
        from core.relationships import calibrate_relationships
        from core.db import get_connection
        conn = get_connection(self.config)
        cur = None
        try:
            cur = conn.cursor()
            cur.execute("SELECT COUNT(*) FROM identity.relationships WHERE status='active'")
            before_count = cur.fetchone()[0]
        finally:
            if cur is not None:
                cur.close()
            conn.close()

        calibrate_relationships(self.config, dry_run=True)

        conn2 = get_connection(self.config)
        cur2 = None
        try:
            cur2 = conn2.cursor()
            cur2.execute("SELECT COUNT(*) FROM identity.relationships WHERE status='active'")
            after_count = cur2.fetchone()[0]
        finally:
            if cur2 is not None:
                cur2.close()
            conn2.close()

        self.assertEqual(before_count, after_count)
