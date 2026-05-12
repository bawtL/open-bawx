# Privacy Tiers Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Classify all chronicle data into four privacy tiers and enforce tier-based filtering on every retrieval path.

**Architecture:** Column-per-table approach — `privacy_tier INT` on segments, observations, relationships, journal. Hybrid classification: heuristic regex patterns for obvious cases (credentials, medical terms), Haiku via pgai for nuanced classification. Enforcement via `WHERE privacy_tier <= $max_tier` on all retrieval queries.

**Tech Stack:** Python 3, psycopg2, pgai (ai.anthropic_generate), FastMCP, pytest

**Design doc:** `docs/plans/2026-03-03-privacy-tiers-design.md`

---

### Task 1: Database schema — privacy tier columns and indexes

**Files:**
- Create: `migrations/003_privacy_tiers.sql`

**Step 1: Write the migration**

```sql
-- migrations/003_privacy_tiers.sql
-- Privacy tier columns: 0=public, 1=personal, 2=sensitive, 3=sovereign

ALTER TABLE memory.segments ADD COLUMN privacy_tier INT NOT NULL DEFAULT 1;
ALTER TABLE identity.observations ADD COLUMN privacy_tier INT NOT NULL DEFAULT 1;
ALTER TABLE identity.relationships ADD COLUMN privacy_tier INT NOT NULL DEFAULT 1;
ALTER TABLE memory.journal ADD COLUMN privacy_tier INT NOT NULL DEFAULT 1;

CREATE INDEX idx_segments_privacy ON memory.segments (privacy_tier);
CREATE INDEX idx_observations_privacy ON identity.observations (privacy_tier);
CREATE INDEX idx_relationships_privacy ON identity.relationships (privacy_tier);
CREATE INDEX idx_journal_privacy ON memory.journal (privacy_tier);
```

**Step 2: Run the migration**

```bash
ssh aegis "docker exec db psql -U postgres -d claude -f -" < migrations/003_privacy_tiers.sql
```

Verify: `ssh aegis "docker exec db psql -U postgres -d claude -c \"SELECT column_name FROM information_schema.columns WHERE table_name = 'observations' AND column_name = 'privacy_tier';\""`
Expected: 1 row with `privacy_tier`

**Step 3: Commit**

```bash
git add migrations/003_privacy_tiers.sql
git commit -m "feat: privacy tier columns on segments, observations, relationships, journal"
```

---

### Task 2: Config — privacy settings

**Files:**
- Modify: `config.yaml`

**Step 1: Append privacy config**

Add to end of `config.yaml`:

```yaml
privacy:
  default_tier: 1
  classification_model: claude-haiku-4-5-20251001
  search_max_tier: 1
  recall_max_tier: 2
  context_max_tier: 1
  session_max_tier: 1
```

**Step 2: Verify config loads**

```bash
python3 -c "import yaml; c = yaml.safe_load(open('config.yaml')); print(c['privacy'])"
```
Expected: `{'default_tier': 1, 'classification_model': 'claude-haiku-4-5-20251001', 'search_max_tier': 1, 'recall_max_tier': 2, 'context_max_tier': 1, 'session_max_tier': 1}`

**Step 3: Commit**

```bash
git add config.yaml
git commit -m "feat: privacy tier configuration defaults"
```

---

### Task 3: Heuristic classification function

**Files:**
- Create: `core/privacy.py`
- Create: `tests/test_privacy.py`

**Context:** The heuristic function is a pure function (no DB, no API). It pattern-matches text content against regex rules and returns a tier integer or `None` (meaning "uncertain, send to Haiku"). This is the fast path — deterministic and free.

**Step 1: Write the failing tests**

```python
# tests/test_privacy.py
"""Tests for privacy tier classification."""

from core.privacy import _heuristic_classify


class TestHeuristicClassify:
    """Test deterministic heuristic classification rules."""

    def test_api_key_is_sovereign(self):
        text = "The API key is sk-ant-abc123def456 for Anthropic access."
        result = _heuristic_classify(text)
        assert result == 3

    def test_password_is_sovereign(self):
        text = "John's database password is hunter2 stored in the .env file."
        result = _heuristic_classify(text)
        assert result == 3

    def test_ssh_key_is_sovereign(self):
        text = "SSH access configured with key at ~/.ssh/id_ed25519 for server login."
        result = _heuristic_classify(text)
        assert result == 3

    def test_ip_address_is_sovereign(self):
        text = "Server runs at 192.168.1.100 port 5432 with PostgreSQL."
        result = _heuristic_classify(text)
        assert result == 3

    def test_server_path_is_sovereign(self):
        text = "Config stored at /home/claude/projects/cognitive-core/.env with credentials."
        result = _heuristic_classify(text)
        assert result == 3

    def test_medical_is_sensitive(self):
        text = "John has been diagnosed with chronic back pain and takes medication daily."
        result = _heuristic_classify(text)
        assert result == 2

    def test_financial_is_sensitive(self):
        text = "John's salary is approximately 45000 euros per year from his pension."
        result = _heuristic_classify(text)
        assert result == 2

    def test_emotional_vulnerability_is_sensitive(self):
        text = "John struggles with anxiety about the future and feels isolated sometimes."
        result = _heuristic_classify(text)
        assert result == 2

    def test_preference_is_none(self):
        """Non-obvious content returns None (needs Haiku)."""
        text = "John prefers dark roast coffee in the morning."
        result = _heuristic_classify(text)
        assert result is None

    def test_technical_preference_is_none(self):
        """Technical preferences are not clear-cut enough for heuristics."""
        text = "John uses PostgreSQL for all database work."
        result = _heuristic_classify(text)
        assert result is None
```

**Step 2: Run tests to verify they fail**

Run: `python3 -m pytest tests/test_privacy.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'core.privacy'`

**Step 3: Write the heuristic function**

```python
# core/privacy.py
"""Privacy tier classification — protect chronicle data by sensitivity level.

Tiers: 0=public, 1=personal, 2=sensitive, 3=sovereign.
"""

import json
import re

from core.db import get_connection, load_env

# --- Heuristic patterns (fast, deterministic, no API cost) ---

# Sovereign (3): credentials, infrastructure, weaponisable
_SOVEREIGN_PATTERNS = [
    r"(?i)\b(?:api[_\s-]?key|secret[_\s-]?key|access[_\s-]?token)\b",
    r"(?i)\bsk-(?:ant-|proj-|or-)\w+",          # Anthropic/OpenRouter keys
    r"(?i)\b(?:password|passwd|passphrase)\b.*(?:is|=|:)",
    r"(?i)\bssh[_\s-]?(?:key|access|login)\b",
    r"(?i)(?:~\/\.ssh\/|id_(?:rsa|ed25519|ecdsa))",
    r"\b\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}\b",  # IP addresses
    r"(?i)(?:\/home\/\w+\/|\/etc\/|\/var\/)\S+\.(?:env|key|pem|conf)",
    r"(?i)\b(?:root|sudo)\s+(?:password|access|login)\b",
]

# Sensitive (2): medical, financial, emotional vulnerability
_SENSITIVE_PATTERNS = [
    r"(?i)\b(?:diagnos(?:ed|is)|medication|prescription|symptom|chronic|therapy|therapist)\b",
    r"(?i)\b(?:anxiety|depress(?:ed|ion)|trauma|grief|suicidal|self-harm)\b",
    r"(?i)\b(?:salary|income|debt|mortgage|bank\s*account|credit\s*card)\b",
    r"(?i)\b(?:pension|savings|financial|net\s*worth)\b.*\b(?:\d+|euros?|dollars?|\$|€)\b",
    r"(?i)\b(?:divorce|custody|affair|estranged|abuse|domestic)\b",
    r"(?i)\b(?:struggles?\s+with|feels?\s+isolated|emotionally?\s+vulnerab)\b",
]


def _heuristic_classify(text: str) -> int | None:
    """Classify text by privacy tier using pattern matching.

    Returns tier (0-3) if a pattern matches, or None if uncertain
    (caller should use Haiku for classification).
    """
    # Check sovereign patterns first (highest priority)
    for pattern in _SOVEREIGN_PATTERNS:
        if re.search(pattern, text):
            return 3

    # Check sensitive patterns
    for pattern in _SENSITIVE_PATTERNS:
        if re.search(pattern, text):
            return 2

    # No clear match — needs Haiku
    return None
```

**Step 4: Run tests to verify they pass**

Run: `python3 -m pytest tests/test_privacy.py -v`
Expected: 10 passed

**Step 5: Commit**

```bash
git add core/privacy.py tests/test_privacy.py
git commit -m "feat: heuristic privacy classification with sovereign and sensitive patterns"
```

---

### Task 4: Haiku classification and classify_entity

**Files:**
- Modify: `core/privacy.py`
- Modify: `tests/test_privacy.py`

**Context:** This adds the Haiku classification path (same pgai pattern as `core/contradictions.py:classify_pair`) and the main `classify_entity` function that tries heuristic first, falls back to Haiku. Also adds `_store_tier` to persist classification to DB.

Reference patterns: `core/contradictions.py:96-120` for `_get_anthropic_api_key` and `_parse_llm_json` — import these directly rather than duplicating.

**Step 1: Write the failing tests**

Add to `tests/test_privacy.py`:

```python
import yaml
from core.privacy import classify_entity, _haiku_classify


def _load_config():
    with open("config.yaml") as f:
        return yaml.safe_load(f)


class TestHaikuClassify:
    """Test Haiku-based classification via pgai."""

    def test_haiku_returns_tier_and_reasoning(self):
        config = _load_config()
        result = _haiku_classify(config, "John prefers dark roast coffee in the morning.")
        assert "privacy_tier" in result
        assert "reasoning" in result
        assert result["privacy_tier"] in (0, 1, 2, 3)


class TestClassifyEntity:
    """Test the full classify_entity pipeline."""

    def test_classify_observation_heuristic(self):
        """Sovereign content uses heuristic (no API call)."""
        config = _load_config()
        result = classify_entity(config, "observation", 1)
        # Should return a result regardless of content
        assert result is not None
        assert "privacy_tier" in result
        assert "method" in result

    def test_classify_stores_tier(self):
        """Classification persists to DB."""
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
```

**Step 2: Run tests to verify they fail**

Run: `python3 -m pytest tests/test_privacy.py::TestClassifyEntity -v`
Expected: FAIL with `ImportError: cannot import name 'classify_entity'`

**Step 3: Write the implementation**

Add to `core/privacy.py`:

```python
import os

from core.contradictions import _get_anthropic_api_key, _parse_llm_json

# --- Classification prompt for Haiku ---

CLASSIFICATION_PROMPT = (
    "You are classifying the privacy sensitivity of a memory entry.\n\n"
    "Content: \"{body}\"\n\n"
    "Classify as exactly one of:\n"
    "- public (0): Safe to share externally. Technical preferences, public project details, general opinions.\n"
    "- personal (1): About the person but not harmful if exposed. Habits, preferences, working style.\n"
    "- sensitive (2): Could cause harm. Health, finances, emotional vulnerability, relationship conflicts.\n"
    "- sovereign (3): Credentials, security architecture, infrastructure details, weaponisable knowledge.\n\n"
    "Respond with ONLY this JSON (no markdown, no explanation outside the JSON):\n"
    '{"privacy_tier": 0, "reasoning": "one sentence"}'
)


# --- Entity type to table/column mapping ---

_ENTITY_MAP = {
    "segment": ("memory.segments", "segment_text"),
    "observation": ("identity.observations", "body"),
    "relationship": ("identity.relationships", "body"),
    "journal": ("memory.journal", "body"),
}


def _haiku_classify(config: dict, text: str) -> dict:
    """Classify text privacy tier using Haiku via pgai."""
    model = config.get("privacy", {}).get(
        "classification_model", "claude-haiku-4-5-20251001"
    )
    prompt = CLASSIFICATION_PROMPT.replace("{body}", text[:2000])

    api_key = _get_anthropic_api_key(config)
    conn = get_connection(config)
    cur = conn.cursor()

    try:
        cur.execute("SET LOCAL ai.anthropic_api_key = %s", (api_key,))
        cur.execute("""
            SELECT ai.anthropic_generate(
                %s,
                jsonb_build_array(
                    jsonb_build_object('role', 'user', 'content', %s)
                ),
                max_tokens => 100,
                temperature => 0.0
            ) -> 'content' -> 0 ->> 'text' AS response
        """, (model, prompt))

        row = cur.fetchone()
        if not row or not row[0]:
            return {"privacy_tier": config.get("privacy", {}).get("default_tier", 1),
                    "reasoning": "Haiku returned empty response, using default"}

        parsed = _parse_llm_json(row[0])
        return {
            "privacy_tier": int(parsed["privacy_tier"]),
            "reasoning": parsed.get("reasoning", ""),
        }
    finally:
        cur.close()
        conn.close()


def _store_tier(config: dict, entity_type: str, entity_id: int, tier: int) -> None:
    """Persist privacy tier to the entity's table."""
    table, _ = _ENTITY_MAP[entity_type]
    conn = get_connection(config)
    cur = conn.cursor()
    try:
        cur.execute(
            f"UPDATE {table} SET privacy_tier = %s WHERE id = %s",
            (tier, entity_id),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()


def classify_entity(config: dict, entity_type: str, entity_id: int) -> dict | None:
    """Classify a single entity's privacy tier.

    Tries heuristic first (fast, free). Falls back to Haiku if uncertain.
    Stores result to DB. Returns dict with privacy_tier, reasoning, method.
    """
    if entity_type not in _ENTITY_MAP:
        raise ValueError(f"Unknown entity type: {entity_type}")

    table, text_col = _ENTITY_MAP[entity_type]

    conn = get_connection(config)
    cur = conn.cursor()
    try:
        cur.execute(f"SELECT {text_col} FROM {table} WHERE id = %s", (entity_id,))
        row = cur.fetchone()
        if not row:
            return None
        text = row[0] or ""
    finally:
        cur.close()
        conn.close()

    # Try heuristic first
    tier = _heuristic_classify(text)
    if tier is not None:
        _store_tier(config, entity_type, entity_id, tier)
        return {"privacy_tier": tier, "reasoning": "heuristic match", "method": "heuristic"}

    # Fall back to Haiku
    result = _haiku_classify(config, text)
    _store_tier(config, entity_type, entity_id, result["privacy_tier"])
    return {
        "privacy_tier": result["privacy_tier"],
        "reasoning": result["reasoning"],
        "method": "haiku",
    }
```

**Step 4: Run tests to verify they pass**

Run: `python3 -m pytest tests/test_privacy.py -v`
Expected: 13 passed (10 heuristic + 3 classify_entity). The Haiku test may require API availability.

**Step 5: Commit**

```bash
git add core/privacy.py tests/test_privacy.py
git commit -m "feat: Haiku classification via pgai and classify_entity pipeline"
```

---

### Task 5: Batch classification and reclassification

**Files:**
- Modify: `core/privacy.py`
- Modify: `tests/test_privacy.py`

**Context:** `batch_classify` processes entities where `privacy_tier = 1` (the default — unclassified). `reclassify_entity` lets the EI override with a manual tier and reason. `privacy_overview` returns stats.

**Step 1: Write the failing tests**

Add to `tests/test_privacy.py`:

```python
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
        # Each should have tier counts
        obs = result["observations"]
        assert "total" in obs
```

**Step 2: Run tests to verify they fail**

Run: `python3 -m pytest tests/test_privacy.py::TestBatchClassify -v`
Expected: FAIL with ImportError

**Step 3: Write the implementation**

Add to `core/privacy.py`:

```python
def batch_classify(config: dict, entity_type: str, limit: int = 100) -> dict:
    """Classify unclassified entities (those still at default tier 1).

    Processes up to `limit` entities. Returns counts.
    """
    if entity_type not in _ENTITY_MAP:
        raise ValueError(f"Unknown entity type: {entity_type}")

    table, text_col = _ENTITY_MAP[entity_type]
    default_tier = config.get("privacy", {}).get("default_tier", 1)

    conn = get_connection(config)
    cur = conn.cursor()
    try:
        cur.execute(
            f"SELECT id FROM {table} WHERE privacy_tier = %s ORDER BY id LIMIT %s",
            (default_tier, limit),
        )
        ids = [r[0] for r in cur.fetchall()]
    finally:
        cur.close()
        conn.close()

    classified = 0
    skipped = 0
    for entity_id in ids:
        try:
            result = classify_entity(config, entity_type, entity_id)
            if result:
                classified += 1
            else:
                skipped += 1
        except Exception:
            skipped += 1

    return {"classified": classified, "skipped": skipped, "total": len(ids)}


def reclassify_entity(
    config: dict, entity_type: str, entity_id: int, tier: int, reason: str
) -> dict:
    """Manually override an entity's privacy tier (EI decision)."""
    if tier not in (0, 1, 2, 3):
        raise ValueError(f"Invalid tier: {tier}")
    if entity_type not in _ENTITY_MAP:
        raise ValueError(f"Unknown entity type: {entity_type}")

    _store_tier(config, entity_type, entity_id, tier)
    return {"privacy_tier": tier, "reasoning": reason, "method": "manual"}


def privacy_overview(config: dict) -> dict:
    """Return privacy tier distribution across all entity types."""
    conn = get_connection(config)
    cur = conn.cursor()
    result = {}

    try:
        for entity_type, (table, _) in _ENTITY_MAP.items():
            cur.execute(f"""
                SELECT privacy_tier, COUNT(*)
                FROM {table}
                GROUP BY privacy_tier
                ORDER BY privacy_tier
            """)
            tiers = {r[0]: r[1] for r in cur.fetchall()}
            total = sum(tiers.values())
            result[f"{entity_type}s"] = {
                "total": total,
                "public": tiers.get(0, 0),
                "personal": tiers.get(1, 0),
                "sensitive": tiers.get(2, 0),
                "sovereign": tiers.get(3, 0),
            }
        return result
    finally:
        cur.close()
        conn.close()
```

**Step 4: Run tests to verify they pass**

Run: `python3 -m pytest tests/test_privacy.py -v`
Expected: 16 passed

**Step 5: Commit**

```bash
git add core/privacy.py tests/test_privacy.py
git commit -m "feat: batch classification, reclassification, and privacy overview"
```

---

### Task 6: Retrieval filtering — search, recall, context, session_start

**Files:**
- Modify: `core/search.py`
- Modify: `core/context.py`
- Modify: `tests/test_privacy.py`

**Context:** Add `max_tier` parameter to all retrieval functions. Default values come from config. Every query that returns segments, observations, or relationships gets `AND privacy_tier <= %(max_tier)s` added to its WHERE clause.

**Step 1: Write the failing tests**

Add to `tests/test_privacy.py`:

```python
from core.search import memory_search, identity_recall, memory_context


class TestRetrievalFiltering:
    def test_memory_search_respects_max_tier(self):
        config = _load_config()
        # Search with max_tier=0 should only return public
        results_public = memory_search(config, "test query", max_tier=0)
        results_all = memory_search(config, "test query", max_tier=3)
        # Public results should be subset of all results
        assert len(results_public) <= len(results_all)

    def test_identity_recall_respects_max_tier(self):
        config = _load_config()
        recall_personal = identity_recall(config, max_tier=1)
        recall_all = identity_recall(config, max_tier=3)
        obs_personal = len(recall_personal.get("observations", []))
        obs_all = len(recall_all.get("observations", []))
        assert obs_personal <= obs_all

    def test_memory_search_default_tier_from_config(self):
        """memory_search uses config default when max_tier not specified."""
        config = _load_config()
        # Should work without explicit max_tier
        results = memory_search(config, "test query")
        assert isinstance(results, list)
```

**Step 2: Run tests to verify they fail**

Run: `python3 -m pytest tests/test_privacy.py::TestRetrievalFiltering -v`
Expected: FAIL with `TypeError: memory_search() got an unexpected keyword argument 'max_tier'`

**Step 3: Modify retrieval functions**

**`core/search.py` — memory_search():** Add `max_tier: int | None = None` parameter. Near the top of the function, resolve default:

```python
if max_tier is None:
    max_tier = config.get("privacy", {}).get("search_max_tier", 1)
```

Add to WHERE clauses: `where_clauses.append("s.privacy_tier <= %(max_tier)s")` and add `max_tier` to params dict.

**`core/search.py` — identity_recall():** Add `max_tier: int | None = None` parameter. Default from config `recall_max_tier`. Add `"o.privacy_tier <= %s"` to `obs_where` and `"r.privacy_tier <= %s"` to `rel_where`.

**`core/search.py` — memory_context():** Add `max_tier: int | None = None` parameter. Default from config `context_max_tier`. Pass `max_tier` through to `memory_search()` call. Add `AND o.privacy_tier <= %s` to the related observations query.

**`core/context.py` — session_start():** Add `max_tier: int | None = None` parameter. Default from config `session_max_tier`. Pass through to `identity_recall()` and `memory_context()` calls. Add `AND j.privacy_tier <= %s` to the journal query in `_get_own_recent_thoughts()`.

**Step 4: Run tests to verify they pass**

Run: `python3 -m pytest tests/test_privacy.py tests/test_search.py -v`
Expected: All pass (existing search tests should still pass since defaults match current behavior — everything is tier 1 and default max_tier is 1)

**Step 5: Commit**

```bash
git add core/search.py core/context.py tests/test_privacy.py
git commit -m "feat: privacy tier filtering on all retrieval paths

memory_search defaults to max_tier=1 (personal), identity_recall to 2
(sensitive), memory_context and session_start to 1 (personal). All
configurable via config.yaml and overridable per-call."
```

---

### Task 7: MCP tools — classify_privacy and privacy_overview

**Files:**
- Modify: `server.py`
- Modify: `tests/test_server.py`

**Context:** Two new MCP tools. Also update existing tool wrappers to accept and pass `max_tier` parameter. Follow the exact pattern of existing tools in server.py.

**Step 1: Add MCP tools to server.py**

Add imports at top of server.py:

```python
from core.privacy import classify_entity as _classify_entity
from core.privacy import batch_classify as _batch_classify
from core.privacy import reclassify_entity as _reclassify_entity
from core.privacy import privacy_overview as _privacy_overview
```

Add tool definitions:

```python
@mcp.tool()
def classify_privacy(
    entity_type: str = "",
    entity_id: int = 0,
    batch: bool = False,
    limit: int = 100,
    tier: int = -1,
    reason: str = "",
) -> dict:
    """Classify privacy tier for chronicle entities.

    For single entity: provide entity_type and entity_id.
    For batch: set batch=True with entity_type.
    For manual reclassification: provide tier (0-3) and reason.
    """
    if tier >= 0 and entity_id > 0:
        return _reclassify_entity(CONFIG, entity_type, entity_id, tier, reason)
    if batch:
        return _batch_classify(CONFIG, entity_type, limit=limit)
    if entity_id > 0:
        return _classify_entity(CONFIG, entity_type, entity_id)
    return {"error": "Provide entity_type with entity_id or batch=True"}


@mcp.tool()
def privacy_overview() -> dict:
    """View privacy tier distribution across all entity types."""
    return _privacy_overview(CONFIG)
```

**Step 2: Update existing tools with max_tier**

Update `memory_search`, `identity_recall`, `memory_context`, and `session_start` tool wrappers in server.py to accept and pass `max_tier` parameter.

**Step 3: Update test_server.py**

Add `"classify_privacy"` and `"privacy_overview"` to `EXPECTED_TOOLS` list. Update tool count from 14 to 16.

**Step 4: Run tests**

Run: `python3 -m pytest tests/test_server.py -v`
Expected: 2 passed (tool list and count)

**Step 5: Commit**

```bash
git add server.py tests/test_server.py
git commit -m "feat: classify_privacy and privacy_overview MCP tools

Also adds max_tier parameter to memory_search, identity_recall,
memory_context, and session_start tool wrappers. 16 tools total."
```

---

### Task 8: Initial batch classification + push

**Files:** No new files — operational task.

**Step 1: Run full test suite**

```bash
python3 -m pytest tests/ -v
```
Expected: All pass

**Step 2: Batch-classify all observations**

```python
from core.privacy import batch_classify
import yaml

with open("config.yaml") as f:
    config = yaml.safe_load(f)

# Run in batches of 100
total = 0
while True:
    result = batch_classify(config, "observation", limit=100)
    total += result["classified"]
    print(f"Classified {total} observations so far ({result['skipped']} skipped)")
    if result["classified"] == 0:
        break
```

**Step 3: Batch-classify all segments**

Same pattern with `entity_type="segment"`.

**Step 4: Classify relationships and journal**

Same pattern with `entity_type="relationship"` and `entity_type="journal"`.

**Step 5: Check distribution**

```python
from core.privacy import privacy_overview
result = privacy_overview(config)
for entity_type, stats in result.items():
    print(f"{entity_type}: {stats}")
```

Verify distribution looks sane — most data should be personal (1), some public (0), some sensitive (2), very few sovereign (3).

**Step 6: Push feature branch**

```bash
git push origin feat/privacy-tiers
```
