"""Tests for privacy tier classification."""

from core.privacy import _heuristic_classify


class TestHeuristicClassify:
    def test_api_key_is_sovereign(self):
        text = "The API key is sk-ant-abc123def456 for Anthropic access."
        assert _heuristic_classify(text) == 3

    def test_password_is_sovereign(self):
        text = "John's database password is hunter2 stored in the .env file."
        assert _heuristic_classify(text) == 3

    def test_ssh_key_is_sovereign(self):
        text = "SSH access configured with key at ~/.ssh/id_ed25519 for server login."
        assert _heuristic_classify(text) == 3

    def test_ip_address_is_sovereign(self):
        text = "Server runs at 192.168.1.100 port 5432 with PostgreSQL."
        assert _heuristic_classify(text) == 3

    def test_server_path_is_sovereign(self):
        text = "Config stored at /home/claude/projects/cognitive-core/.env with credentials."
        assert _heuristic_classify(text) == 3

    def test_medical_is_sensitive(self):
        text = "John has been diagnosed with chronic back pain and takes medication daily."
        assert _heuristic_classify(text) == 2

    def test_financial_is_sensitive(self):
        text = "John's salary is approximately 45000 euros per year from his pension."
        assert _heuristic_classify(text) == 2

    def test_emotional_vulnerability_is_sensitive(self):
        text = "John struggles with anxiety about the future and feels isolated sometimes."
        assert _heuristic_classify(text) == 2

    def test_preference_returns_none(self):
        text = "John prefers dark roast coffee in the morning."
        assert _heuristic_classify(text) is None

    def test_technical_preference_returns_none(self):
        text = "John uses PostgreSQL for all database work."
        assert _heuristic_classify(text) is None


import yaml
from core.privacy import classify_entity, _haiku_classify


def _load_config():
    with open("config.yaml") as f:
        return yaml.safe_load(f)


class TestHaikuClassify:
    def test_haiku_returns_tier_and_reasoning(self):
        config = _load_config()
        result = _haiku_classify(config, "John prefers dark roast coffee in the morning.")
        assert "privacy_tier" in result
        assert "reasoning" in result
        assert result["privacy_tier"] in (0, 1, 2, 3)


class TestClassifyEntity:
    def test_classify_observation(self):
        config = _load_config()
        result = classify_entity(config, "observation", 1)
        assert result is not None
        assert "privacy_tier" in result
        assert "method" in result

    def test_classify_stores_tier(self):
        config = _load_config()
        from core.db import get_connection
        result = classify_entity(config, "observation", 1)
        conn = get_connection(config)
        cur = conn.cursor()
        cur.execute("SELECT privacy_tier FROM identity.observations WHERE id = 1")
        row = cur.fetchone()
        cur.close()
        conn.close()
        assert row is not None
        assert row[0] == result["privacy_tier"]

    def test_classify_nonexistent_returns_none(self):
        config = _load_config()
        result = classify_entity(config, "observation", 999999)
        assert result is None


from core.privacy import batch_classify, reclassify_entity, privacy_overview


class TestBatchClassify:
    def test_batch_returns_counts(self):
        config = _load_config()
        result = batch_classify(config, "observation", limit=5)
        assert "classified" in result
        assert "skipped" in result
        assert isinstance(result["classified"], int)


class TestReclassifyEntity:
    def test_reclassify_changes_tier(self):
        config = _load_config()
        result = reclassify_entity(config, "observation", 1, tier=0, reason="Public project info")
        assert result["privacy_tier"] == 0
        assert result["method"] == "manual"
        # Verify it persisted
        from core.db import get_connection
        conn = get_connection(config)
        cur = conn.cursor()
        cur.execute("SELECT privacy_tier FROM identity.observations WHERE id = 1")
        assert cur.fetchone()[0] == 0
        cur.close()
        conn.close()


class TestPrivacyOverview:
    def test_overview_returns_stats(self):
        config = _load_config()
        result = privacy_overview(config)
        assert "observations" in result
        assert "segments" in result
        obs = result["observations"]
        assert "total" in obs
        assert "public" in obs
        assert "personal" in obs
        assert "sensitive" in obs
        assert "sovereign" in obs


from core.search import memory_search, identity_recall, memory_context


class TestRetrievalFiltering:
    def test_memory_search_respects_max_tier(self):
        config = _load_config()
        results_public = memory_search(config, "test", max_tier=0)
        results_all = memory_search(config, "test", max_tier=3)
        assert len(results_public) <= len(results_all)

    def test_identity_recall_respects_max_tier(self):
        config = _load_config()
        recall_personal = identity_recall(config, max_tier=1)
        recall_all = identity_recall(config, max_tier=3)
        obs_personal = len(recall_personal.get("observations", []))
        obs_all = len(recall_all.get("observations", []))
        assert obs_personal <= obs_all

    def test_memory_search_default_tier_from_config(self):
        config = _load_config()
        results = memory_search(config, "test")
        assert isinstance(results, list)
