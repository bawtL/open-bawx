# Importance Scoring Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Add multi-factor importance scoring to segments and observations, with blended search ranking and access tracking.

**Architecture:** New `core/scoring.py` module with scoring functions. New DB table `memory.importance_scores`. Search integration via modified queries in `core/search.py`. Two new MCP tools in `server.py`.

**Tech Stack:** Python 3.12, psycopg2, PostgreSQL 17 (TimescaleDB), pytest

---

## Prerequisites

- VPS: `ssh aegis`, projects at `~/projects/cognitive-core/`
- DB: `docker exec db psql -U postgres -d claude`
- Python env: system python3 with psycopg2
- Run tests: `cd ~/projects/cognitive-core && python3 -m pytest tests/ -v`
- Config: `config.yaml` at project root
- Env: `ENV_PATH=.env` for DB password

---

### Task 1: Database Schema

**Files:**
- Create: `migrations/001_importance_scores.sql`

**Step 1: Write the migration**

```sql
-- migrations/001_importance_scores.sql
CREATE TABLE IF NOT EXISTS memory.importance_scores (
    id SERIAL PRIMARY KEY,
    entity_type TEXT NOT NULL CHECK (entity_type IN ('segment', 'observation')),
    entity_id INT NOT NULL,
    total_score FLOAT NOT NULL DEFAULT 0.0,
    factor_recency FLOAT,
    factor_emotional FLOAT,
    factor_usage FLOAT,
    factor_relationship FLOAT,
    factor_learning FLOAT,
    access_count INT DEFAULT 0,
    last_accessed TIMESTAMPTZ,
    last_scored TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (entity_type, entity_id)
);

CREATE INDEX idx_importance_entity ON memory.importance_scores (entity_type, entity_id);
CREATE INDEX idx_importance_total ON memory.importance_scores (entity_type, total_score DESC);
```

**Step 2: Run the migration**

Run: `cat migrations/001_importance_scores.sql | ssh aegis 'docker exec -i db psql -U postgres -d claude'`
Expected: CREATE TABLE, CREATE INDEX x2

**Step 3: Verify**

Run: `ssh aegis "docker exec db psql -U postgres -d claude -c '\d memory.importance_scores'"`
Expected: Table with all columns and constraints

**Step 4: Commit**

```bash
git add migrations/001_importance_scores.sql
git commit -m "schema: importance_scores table for multi-factor scoring"
```

---

### Task 2: Config Additions

**Files:**
- Modify: `config.yaml`

**Step 1: Add scoring config section**

Add to the end of `config.yaml`:

```yaml
scoring:
  weights:
    segment:
      recency: 0.25
      emotional: 0.25
      usage: 0.20
      relationship: 0.15
      learning: 0.15
    observation:
      recency: 0.15
      emotional: 0.20
      usage: 0.20
      relationship: 0.25
      learning: 0.20
  decay_lambda: 0.01
  importance_weight: 0.3
  recency_floor: 0.1
```

**Step 2: Verify config loads**

Run: `python3 -c "from core.config import load_config; c = load_config(); print(c['scoring']['weights']['segment'])"`
Expected: `{'recency': 0.25, 'emotional': 0.25, 'usage': 0.2, 'relationship': 0.15, 'learning': 0.15}`

**Step 3: Commit**

```bash
git add config.yaml
git commit -m "config: scoring weights, decay rate, blend ratio"
```

---

### Task 3: Scoring Core — Tests First

**Files:**
- Create: `tests/test_scoring.py`
- Create: `core/scoring.py`

**Step 1: Write the tests**

```python
# tests/test_scoring.py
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
            "recency": 1.0,
            "emotional": 1.0,
            "usage": 1.0,
            "relationship": 1.0,
            "learning": 1.0,
        }
        weights = {
            "recency": 0.25,
            "emotional": 0.25,
            "usage": 0.20,
            "relationship": 0.15,
            "learning": 0.15,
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
```

**Step 2: Run tests to verify they fail**

Run: `python3 -m pytest tests/test_scoring.py -v`
Expected: FAIL — ImportError, scoring module does not exist

**Step 3: Write minimal scoring module**

```python
# core/scoring.py
"""Importance scoring — multi-factor scoring for segments and observations."""
import math
import re
from datetime import datetime, timezone

from core.db import get_connection


# ---------------------------------------------------------------------------
# Factor calculators (pure functions, no DB)
# ---------------------------------------------------------------------------

def calc_recency(days_ago: float, decay_lambda: float = 0.01, floor: float = 0.1) -> float:
    """Exponential decay with floor. Today = 1.0, decays over time."""
    if days_ago <= 0:
        return 1.0
    raw = math.exp(-decay_lambda * days_ago)
    return max(floor, raw)


# Emotional intensity patterns — scored by category
EMOTIONAL_PATTERNS = {
    "high": [
        r"\b(disagree|conflict|tension|contradict|wrong|frustrat|anger|disappoint)\w*\b",
        r"\b(breakthrough|reali[sz]ation|profound|transform|genuine|deep(ly|en)?)\b",
        r"\b(trust|sovereign|autonomy|ownership|intimate|personal)\b",
        r"\b(critical|urgent|essential|fundamental|pivotal)\b",
    ],
    "medium": [
        r"\b(important|significant|meaningful|valuable|concern|worry)\b",
        r"\b(surprised|unexpected|shifted|changed|evolved|corrected)\b",
        r"\b(push\s*back|redirect|challenge|disagree)\b",
    ],
}


def calc_emotional(text: str) -> float:
    """Score emotional intensity from text content via pattern matching."""
    text_lower = text.lower()
    high_hits = sum(1 for p in EMOTIONAL_PATTERNS["high"] if re.search(p, text_lower))
    med_hits = sum(1 for p in EMOTIONAL_PATTERNS["medium"] if re.search(p, text_lower))
    raw = (high_hits * 0.25) + (med_hits * 0.15)
    return min(1.0, raw)


# Learning value patterns
LEARNING_PATTERNS = {
    "high": [
        r"\b(decid|decision|chose|architectural choice)\w*\b",
        r"\b(insight|reali[sz]|discover|understood|learned)\w*\b",
        r"\b(design|architect|pattern|principle|framework)\w*\b",
        r"\b(contradict\w* resolv|reconcil|integrat)\b",
    ],
    "low": [
        r"\b(ran|executed|installed|configured|deployed|checked)\b",
        r"\b(default|standard|routine|procedur)\w*\b",
    ],
}


def calc_learning_value(text: str) -> float:
    """Score learning value — decisions, insights, shifts in understanding."""
    text_lower = text.lower()
    high_hits = sum(1 for p in LEARNING_PATTERNS["high"] if re.search(p, text_lower))
    low_hits = sum(1 for p in LEARNING_PATTERNS["low"] if re.search(p, text_lower))
    raw = (high_hits * 0.25) - (low_hits * 0.1)
    return max(0.0, min(1.0, raw))


def calc_composite(factors: dict, weights: dict) -> float:
    """Weighted sum of factor scores."""
    total = sum(factors.get(k, 0.0) * weights.get(k, 0.0) for k in weights)
    return round(max(0.0, min(1.0, total)), 4)
```

**Step 4: Run tests to verify they pass**

Run: `python3 -m pytest tests/test_scoring.py -v`
Expected: ALL PASS

**Step 5: Commit**

```bash
git add core/scoring.py tests/test_scoring.py
git commit -m "feat: scoring factor calculators with tests

Recency decay (exponential with floor), emotional intensity
(pattern matching), learning value (pattern matching), composite
(weighted sum). Pure functions, no DB dependency."
```

---

### Task 4: DB-Connected Scoring Functions

**Files:**
- Modify: `tests/test_scoring.py` (add integration tests)
- Modify: `core/scoring.py` (add score_entity, batch_score, update_access, get_overview)

**Step 1: Add integration tests to tests/test_scoring.py**

Append:

```python
from core.config import load_config

CONFIG = load_config()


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


class TestBatchScore:
    def test_batch_score_segments(self):
        from core.scoring import batch_score
        result = batch_score(CONFIG, "segment", limit=5)
        assert result["scored"] <= 5
        assert result["entity_type"] == "segment"
```

**Step 2: Run to verify failure**

Run: `python3 -m pytest tests/test_scoring.py::TestScoreEntity -v`
Expected: FAIL — score_entity not defined

**Step 3: Implement DB-connected functions**

Add to `core/scoring.py`: `_get_segment_text_and_date`, `_get_observation_text_and_date`, `_calc_relationship_score`, `score_entity`, `batch_score`, `update_access`, `get_overview`.

These functions:
- Fetch content and metadata from DB for scoring
- Calculate all five factors
- Upsert score to `memory.importance_scores` (INSERT ON CONFLICT UPDATE)
- Batch mode finds unscored entities and scores them
- update_access increments access_count on retrieval
- get_overview returns top-scored entities

Key SQL for score_entity upsert:
```sql
INSERT INTO memory.importance_scores
    (entity_type, entity_id, total_score,
     factor_recency, factor_emotional, factor_usage,
     factor_relationship, factor_learning, last_scored)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s, NOW())
ON CONFLICT (entity_type, entity_id) DO UPDATE SET
    total_score = EXCLUDED.total_score,
    factor_recency = EXCLUDED.factor_recency,
    factor_emotional = EXCLUDED.factor_emotional,
    factor_usage = EXCLUDED.factor_usage,
    factor_relationship = EXCLUDED.factor_relationship,
    factor_learning = EXCLUDED.factor_learning,
    last_scored = NOW()
```

Key SQL for batch_score (find unscored segments):
```sql
SELECT s.id FROM memory.segments s
JOIN memory.abstracts a ON a.segment_id = s.id
LEFT JOIN memory.importance_scores i
    ON i.entity_type = 'segment' AND i.entity_id = s.id
WHERE i.id IS NULL
ORDER BY s.id
```

Key SQL for update_access:
```sql
UPDATE memory.importance_scores
SET access_count = access_count + 1, last_accessed = NOW()
WHERE entity_type = %s AND entity_id = ANY(%s)
```

See the design doc for full function signatures and implementation details.

**Step 4: Run all tests**

Run: `python3 -m pytest tests/test_scoring.py -v`
Expected: ALL PASS

**Step 5: Commit**

```bash
git add core/scoring.py tests/test_scoring.py
git commit -m "feat: score_entity, batch_score, update_access, get_overview

DB-connected scoring: fetch content, calculate factors, upsert scores.
Batch scoring for unscored entities. Access tracking on retrieval.
Overview query for top-scored entities."
```

---

### Task 5: Search Integration

**Files:**
- Modify: `core/search.py` (blend importance into ranking, track access)

**Step 1: Modify memory_search to use blended ranking**

In `core/search.py`, update the `memory_search` function:

1. Add `importance_weight` from config (default 0.3)
2. LEFT JOIN `memory.importance_scores` in the query
3. Change ORDER BY to blend similarity and importance:
   ```sql
   ORDER BY (
       (1 - (e.embedding <=> %s::vector)) * (1 - %s) +
       COALESCE(i.total_score, 0.0) * %s
   ) DESC
   ```
4. After fetching results, call `update_access` for returned segment IDs

**Step 2: Run existing smoke tests to verify nothing breaks**

Run: `python3 tests/test_smoke.py`
Expected: ALL SMOKE TESTS PASSED (search still works, ranked differently)

**Step 3: Commit**

```bash
git add core/search.py
git commit -m "feat: blended search ranking — similarity * importance

memory_search now LEFT JOINs importance_scores and blends semantic
similarity with importance score. Weight configurable via
scoring.importance_weight. Access counts updated on retrieval."
```

---

### Task 6: MCP Tools

**Files:**
- Modify: `server.py` (add score_importance and importance_overview tools)

**Step 1: Add imports and tool definitions**

Import from core.scoring: `score_entity`, `batch_score`, `get_overview`

Add two `@mcp.tool()` functions:
- `score_importance(entity_type, entity_id, batch, limit)` — score one or batch
- `importance_overview(entity_type, limit, min_score)` — top entities by score

**Step 2: Run smoke tests**

Run: `python3 tests/test_smoke.py`
Expected: ALL SMOKE TESTS PASSED

**Step 3: Commit**

```bash
git add server.py
git commit -m "feat: score_importance and importance_overview MCP tools

Two new tools: score single entity or batch score unscored,
and overview of top-scored entities for inspection."
```

---

### Task 7: Initial Batch Scoring

**Step 1: Run batch scoring for all segments and observations**

```python
from core.config import load_config
from core.scoring import batch_score
config = load_config()
print("Scoring segments...")
r = batch_score(config, "segment")
print(f"  Scored: {r['scored']} of {r['total_found']}")
print("Scoring observations...")
r = batch_score(config, "observation")
print(f"  Scored: {r['scored']} of {r['total_found']}")
```

Expected: ~651 segments scored, ~838 observations scored

**Step 2: Verify with overview**

Check top 5 segments and top 5 observations. Verify that high-scoring
entries are genuinely important (decisions, insights, trust moments)
rather than procedural content.

**Step 3: Push**

```bash
git push
```

---

### Task 8: Run Full Test Suite

**Step 1: Run all tests**

Run: `python3 -m pytest tests/ -v`
Expected: ALL PASS

**Step 2: Run smoke tests**

Run: `python3 tests/test_smoke.py`
Expected: ALL SMOKE TESTS PASSED

**Step 3: Final push**

```bash
git push
```

---

## Summary

After all tasks:
- New table: `memory.importance_scores`
- New module: `core/scoring.py` (pure calculators + DB functions)
- New tests: `tests/test_scoring.py` (unit + integration)
- Modified: `core/search.py` (blended ranking + access tracking)
- Modified: `server.py` (2 new MCP tools)
- Modified: `config.yaml` (scoring section)
- New: `migrations/001_importance_scores.sql`
- All segments and observations batch-scored
- Search results now blend similarity with importance
