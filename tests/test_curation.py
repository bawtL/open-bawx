"""Tests for Opus curation — confidence calibration and duplicate detection."""
import pytest
from core.config import load_config
from core.curation import calibrate_confidence, apply_confidence_calibration, find_duplicates


@pytest.fixture(scope="module")
def config():
    return load_config()


class TestCalibrateConfidence:
    def test_returns_structure(self, config):
        result = calibrate_confidence(config)
        assert "total_active_observations" in result
        assert "updates_needed" in result
        assert "preview" in result
        assert isinstance(result["total_active_observations"], int)
        assert isinstance(result["preview"], list)

    def test_total_is_positive(self, config):
        result = calibrate_confidence(config)
        assert result["total_active_observations"] > 0

    def test_preview_entries_have_fields(self, config):
        result = calibrate_confidence(config)
        if result["preview"]:
            entry = result["preview"][0]
            assert "id" in entry
            assert "title" in entry
            assert "old_confidence" in entry
            assert "new_confidence" in entry
            assert "evidence_count" in entry

    def test_new_confidence_in_range(self, config):
        result = calibrate_confidence(config)
        for entry in result["preview"]:
            assert 0.0 <= entry["new_confidence"] <= 0.9


class TestApplyConfidenceCalibration:
    def test_applies_and_returns_count(self, config):
        result = apply_confidence_calibration(config)
        assert "calibrated" in result
        assert isinstance(result["calibrated"], int)
        assert result["calibrated"] > 0

    def test_idempotent(self, config):
        """Running calibration twice should produce same result second time."""
        first = apply_confidence_calibration(config)
        # After first run, preview should show fewer or zero changes
        preview = calibrate_confidence(config)
        # All observations should now match their calibrated value
        assert preview["updates_needed"] == 0


class TestFindDuplicates:
    def test_returns_list(self, config):
        result = find_duplicates(config)
        assert isinstance(result, list)

    def test_pair_structure(self, config):
        result = find_duplicates(config)
        if result:
            pair = result[0]
            assert "id_a" in pair
            assert "id_b" in pair
            assert "title_a" in pair
            assert "title_b" in pair
            assert "similarity" in pair
            assert pair["similarity"] >= 0.8

    def test_lower_threshold_finds_more(self, config):
        strict = find_duplicates(config, similarity_threshold=0.9)
        relaxed = find_duplicates(config, similarity_threshold=0.6)
        assert len(relaxed) >= len(strict)
