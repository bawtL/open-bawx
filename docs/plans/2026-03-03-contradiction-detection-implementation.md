# Contradiction Detection Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Detect contradictions between identity observations using embedding similarity for candidate selection and Haiku classification via pgai for relationship assessment, with EI-driven resolution.

**Architecture:** New `core/contradictions.py` module. Observation embeddings stored in `identity.observation_embeddings`. Classification pairs stored in `memory.contradictions`. Haiku called from Python via psycopg2 executing `ai.anthropic_generate`. Two new MCP tools. Session start surfaces unresolved contradictions.

**Tech Stack:** Python 3.12, psycopg2, PostgreSQL 17 (TimescaleDB), pgai extension, pgvector, Voyage-3 API, Anthropic API (Haiku), pytest

---

## Prerequisites

- VPS: `ssh aegis`, projects at `~/projects/cognitive-core/`
- DB: `docker exec db psql -U postgres -d claude`
- Python env: system python3 with psycopg2, voyageai
- Run tests: `cd ~/projects/cognitive-core && python3 -m pytest tests/ -v`
- Config: `config.yaml` at project root
- Env: `ENV_PATH=.env` for DB password and API keys
- pgai extension installed in claude DB (`CREATE EXTENSION ai`)
- API key set per-connection: `SET ai.anthropic_api_key = '<key>'`

---

### Task 1: Database Schema

**Files:**
- Create: `migrations/002_contradictions.sql`

**Step 1: Write the migration**

```sql
-- migrations/002_contradictions.sql
-- Observation embeddings for similarity search
CREATE TABLE IF NOT EXISTS identity.observation_embeddings (
    id SERIAL PRIMARY KEY,
    observation_id INT UNIQUE NOT NULL
        REFERENCES identity.observations(id) ON DELETE CASCADE,
    embedding vector(1024),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_obs_embed_observation
    ON identity.observation_embeddings (observation_id);

-- Contradiction tracking
CREATE TABLE IF NOT EXISTS memory.contradictions (
    id SERIAL PRIMARY KEY,
    observation_a INT NOT NULL REFERENCES identity.observations(id),
    observation_b INT NOT NULL REFERENCES identity.observations(id),
    relationship TEXT NOT NULL
        CHECK (relationship IN ('contradicting', 'superseding', 'evolving', 'supporting', 'neutral')),
    confidence FLOAT NOT NULL,
    reasoning TEXT,
    status TEXT NOT NULL DEFAULT 'unresolved'
        CHECK (status IN ('unresolved', 'resolved', 'dismissed')),
    resolution TEXT,
    resolved_at TIMESTAMPTZ,
    detected_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    model_used TEXT,
    CHECK (observation_a < observation_b),
    UNIQUE (observation_a, observation_b)
);

CREATE INDEX idx_contradictions_status ON memory.contradictions (status);
CREATE INDEX idx_contradictions_obs_a ON memory.contradictions (observation_a);
CREATE INDEX idx_contradictions_obs_b ON memory.contradictions (observation_b);
```

**Step 2: Run the migration**

Run: `cat migrations/002_contradictions.sql | ssh aegis 'docker exec -i db psql -U postgres -d claude'`
Expected: CREATE TABLE x2, CREATE INDEX x4

**Step 3: Verify**

Run: `ssh aegis "docker exec db psql -U postgres -d claude -c '\d identity.observation_embeddings'" && ssh aegis "docker exec db psql -U postgres -d claude -c '\d memory.contradictions'"`
Expected: Both tables with all columns and constraints

**Step 4: Commit**

```bash
git add migrations/002_contradictions.sql
git commit -m "schema: observation embeddings and contradictions tables"
```

---

### Task 2: Config Additions

**Files:**
- Modify: `config.yaml`

**Step 1: Append contradictions config**

Add to end of `config.yaml`:

```yaml
contradictions:
  similarity_threshold: 0.7
  classification_model: claude-haiku-4-5-20251001
  auto_resolve_confidence: 0.8
  max_batch_size: 50
```

**Step 2: Verify config loads**

Run: `ssh aegis 'cd ~/projects/cognitive-core && python3 -c "from core.config import load_config; c = load_config(); print(c[\"contradictions\"])"'`
Expected: `{'similarity_threshold': 0.7, 'classification_model': 'claude-haiku-4-5-20251001', 'auto_resolve_confidence': 0.8, 'max_batch_size': 50}`

**Step 3: Commit**

```bash
git add config.yaml
git commit -m "config: contradiction detection settings"
```

---

### Task 3: Observation Embedding Functions

**Files:**
- Create: `tests/test_contradictions.py`
- Create: `core/contradictions.py`

**Step 1: Write the embedding tests**

```python
# tests/test_contradictions.py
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
        # Second call should return existing, not re-embed
        assert r2.get("already_embedded", False) is True


class TestBatchEmbedObservations:
    def test_batch_embed(self):
        from core.contradictions import batch_embed_observations
        result = batch_embed_observations(CONFIG, limit=5)
        assert result["embedded"] <= 5
        assert "skipped" in result
```

**Step 2: Run tests to verify they fail**

Run: `ssh aegis 'cd ~/projects/cognitive-core && python3 -m pytest tests/test_contradictions.py -v'`
Expected: FAIL — ImportError, contradictions module does not exist

**Step 3: Write embedding functions**

```python
# core/contradictions.py
"""Contradiction detection — find and classify conflicting observations."""
import json
import os
from datetime import datetime, timezone

from core.db import get_connection, load_env
from core.embeddings import get_client as get_voyage_client


# ---------------------------------------------------------------------------
# Observation embedding
# ---------------------------------------------------------------------------

def embed_observation(config: dict, observation_id: int) -> dict | None:
    """Embed a single observation's body text with Voyage-3.

    Returns dict with observation_id and dimensions, or None if observation
    doesn't exist. Skips if already embedded (idempotent).
    """
    conn = get_connection(config)
    cur = conn.cursor()

    try:
        # Check if already embedded
        cur.execute("""
            SELECT id FROM identity.observation_embeddings
            WHERE observation_id = %s
        """, (observation_id,))
        if cur.fetchone():
            return {"observation_id": observation_id, "dimensions": 1024, "already_embedded": True}

        # Fetch observation text
        cur.execute("""
            SELECT title, body FROM identity.observations
            WHERE id = %s AND status = 'active'
        """, (observation_id,))
        row = cur.fetchone()
        if not row:
            return None

        title, body = row
        text = f"{title}: {body}" if title else body

        # Embed with Voyage
        client = get_voyage_client(config)
        model = config["voyage"]["model"]
        result = client.embed([text], model=model, input_type="document")
        embedding = result.embeddings[0]

        vec_literal = "[" + ",".join(str(v) for v in embedding) + "]"

        cur.execute("""
            INSERT INTO identity.observation_embeddings (observation_id, embedding)
            VALUES (%s, %s::vector)
            ON CONFLICT (observation_id) DO NOTHING
        """, (observation_id, vec_literal))
        conn.commit()

        return {"observation_id": observation_id, "dimensions": len(embedding)}

    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()


def batch_embed_observations(config: dict, limit: int = 100) -> dict:
    """Embed observations that don't have embeddings yet."""
    conn = get_connection(config)
    cur = conn.cursor()

    try:
        cur.execute("""
            SELECT o.id FROM identity.observations o
            LEFT JOIN identity.observation_embeddings oe ON oe.observation_id = o.id
            WHERE o.status = 'active' AND oe.id IS NULL
            ORDER BY o.id
            LIMIT %s
        """, (limit,))
        ids = [row[0] for row in cur.fetchall()]
    finally:
        cur.close()
        conn.close()

    embedded = 0
    skipped = 0
    for obs_id in ids:
        result = embed_observation(config, obs_id)
        if result and not result.get("already_embedded"):
            embedded += 1
        else:
            skipped += 1

    return {"embedded": embedded, "skipped": skipped, "total_found": len(ids)}
```

**Step 4: Run tests to verify they pass**

Run: `ssh aegis 'cd ~/projects/cognitive-core && python3 -m pytest tests/test_contradictions.py -v'`
Expected: ALL PASS

**Step 5: Commit**

```bash
git add core/contradictions.py tests/test_contradictions.py
git commit -m "feat: observation embedding with Voyage-3

Embed observation bodies for similarity search. Idempotent — skips
already-embedded observations. Batch mode for bulk embedding."
```

---

### Task 4: Candidate Selection and Classification

**Files:**
- Modify: `tests/test_contradictions.py` (add tests)
- Modify: `core/contradictions.py` (add find_candidates, classify_pair, detect_for_observation)

**Step 1: Add tests**

Append to `tests/test_contradictions.py`:

```python
class TestFindCandidates:
    def test_finds_similar_observations(self):
        from core.contradictions import find_candidates, batch_embed_observations
        # Ensure some observations are embedded first
        batch_embed_observations(CONFIG, limit=20)
        candidates = find_candidates(CONFIG, 1)
        assert isinstance(candidates, list)
        # Each candidate should have observation_id and similarity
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
        if result is not None:  # may be None if observations don't exist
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
```

**Step 2: Run to verify failure**

Run: `ssh aegis 'cd ~/projects/cognitive-core && python3 -m pytest tests/test_contradictions.py::TestFindCandidates -v'`
Expected: FAIL — find_candidates not defined

**Step 3: Implement detection functions**

Add to `core/contradictions.py`:

```python
# ---------------------------------------------------------------------------
# Candidate selection
# ---------------------------------------------------------------------------

def find_candidates(
    config: dict,
    observation_id: int,
    threshold: float = 0.0,
) -> list[dict]:
    """Find observations similar enough to potentially contradict.

    Uses embedding cosine similarity. Only compares against active observations
    for the same person.
    """
    if threshold <= 0:
        threshold = config["contradictions"]["similarity_threshold"]

    conn = get_connection(config)
    cur = conn.cursor()

    try:
        # Get this observation's embedding and person_id
        cur.execute("""
            SELECT oe.embedding, o.person_id
            FROM identity.observation_embeddings oe
            JOIN identity.observations o ON o.id = oe.observation_id
            WHERE oe.observation_id = %s
        """, (observation_id,))
        row = cur.fetchone()
        if not row:
            return []

        embedding, person_id = row

        # Find similar observations (excluding self)
        cur.execute("""
            SELECT
                oe.observation_id,
                1 - (oe.embedding <=> %s::vector) AS similarity
            FROM identity.observation_embeddings oe
            JOIN identity.observations o ON o.id = oe.observation_id
            WHERE oe.observation_id != %s
              AND o.person_id = %s
              AND o.status = 'active'
              AND 1 - (oe.embedding <=> %s::vector) >= %s
            ORDER BY oe.embedding <=> %s::vector
            LIMIT 20
        """, (str(embedding), observation_id, person_id,
              str(embedding), threshold, str(embedding)))

        return [
            {"observation_id": row[0], "similarity": round(float(row[1]), 4)}
            for row in cur.fetchall()
        ]

    finally:
        cur.close()
        conn.close()


# ---------------------------------------------------------------------------
# Classification via pgai
# ---------------------------------------------------------------------------

CLASSIFICATION_PROMPT = """You are analysing two observations about the same person from a memory system.
Classify their relationship.

Observation A (created {date_a}): "{body_a}"
Observation B (created {date_b}): "{body_b}"

Classify as exactly one of:
- supporting: A reinforces or is consistent with B
- neutral: A and B are about unrelated topics despite textual similarity
- contradicting: A and B make incompatible claims about the same thing
- superseding: The newer observation is a factual update that replaces the older
- evolving: A genuine change over time — both were correct in their era

Respond with ONLY this JSON (no markdown, no explanation outside the JSON):
{{"relationship": "...", "confidence": 0.0-1.0, "reasoning": "one sentence"}}"""


def _get_anthropic_api_key(config: dict) -> str:
    """Get the Anthropic API key from env or .env file."""
    env_path = config.get("env_path", "")
    file_env = load_env(env_path) if env_path else {}
    return os.environ.get("ANTHROPIC_API_KEY") or file_env.get("ANTHROPIC_API_KEY", "")


def classify_pair(
    config: dict,
    obs_a_id: int,
    obs_b_id: int,
) -> dict | None:
    """Classify the relationship between two observations using Haiku via pgai.

    Returns dict with relationship, confidence, reasoning. Or None if
    either observation doesn't exist.
    """
    model = config["contradictions"]["classification_model"]
    api_key = _get_anthropic_api_key(config)

    conn = get_connection(config)
    cur = conn.cursor()

    try:
        # Fetch both observations
        cur.execute("""
            SELECT id, title, body, created_at
            FROM identity.observations
            WHERE id IN (%s, %s) AND status = 'active'
        """, (obs_a_id, obs_b_id))
        rows = {row[0]: row for row in cur.fetchall()}
        if obs_a_id not in rows or obs_b_id not in rows:
            return None

        a = rows[obs_a_id]
        b = rows[obs_b_id]

        prompt = CLASSIFICATION_PROMPT.format(
            date_a=str(a[3].date()) if a[3] else "unknown",
            body_a=f"{a[1]}: {a[2]}" if a[1] else a[2],
            date_b=str(b[3].date()) if b[3] else "unknown",
            body_b=f"{b[1]}: {b[2]}" if b[1] else b[2],
        )

        # Set API key and call Haiku via pgai
        cur.execute("SET LOCAL ai.anthropic_api_key = %s", (api_key,))
        cur.execute("""
            SELECT ai.anthropic_generate(
                %s,
                jsonb_build_array(
                    jsonb_build_object('role', 'user', 'content', %s)
                ),
                max_tokens => 200,
                temperature => 0.0
            ) -> 'content' -> 0 -> 'text' AS response
        """, (model, prompt))

        response_text = cur.fetchone()[0]
        # Strip quotes if returned as JSON string
        if response_text.startswith('"') and response_text.endswith('"'):
            response_text = json.loads(response_text)

        result = json.loads(response_text)

        return {
            "observation_a": obs_a_id,
            "observation_b": obs_b_id,
            "relationship": result["relationship"],
            "confidence": float(result["confidence"]),
            "reasoning": result.get("reasoning", ""),
            "model_used": model,
        }

    finally:
        cur.close()
        conn.close()


# ---------------------------------------------------------------------------
# Detection pipeline
# ---------------------------------------------------------------------------

def detect_for_observation(
    config: dict,
    observation_id: int,
) -> dict:
    """Run full detection pipeline for a single observation.

    1. Ensure observation is embedded
    2. Find candidates by similarity
    3. Classify each pair
    4. Store results (skip already-examined pairs)
    """
    # Ensure embedded
    embed_observation(config, observation_id)

    # Find candidates
    candidates = find_candidates(config, observation_id)

    pairs = []
    for candidate in candidates:
        cand_id = candidate["observation_id"]

        # Canonical ordering: lower ID first
        a_id = min(observation_id, cand_id)
        b_id = max(observation_id, cand_id)

        # Skip if already examined
        conn = get_connection(config)
        cur = conn.cursor()
        try:
            cur.execute("""
                SELECT id FROM memory.contradictions
                WHERE observation_a = %s AND observation_b = %s
            """, (a_id, b_id))
            if cur.fetchone():
                continue
        finally:
            cur.close()
            conn.close()

        # Classify
        result = classify_pair(config, observation_id, cand_id)
        if result is None:
            continue

        # Store
        _store_contradiction(config, a_id, b_id, result)
        pairs.append(result)

    return {
        "observation_id": observation_id,
        "candidates_found": len(candidates),
        "classified": len(pairs),
        "pairs": pairs,
    }


def _store_contradiction(config: dict, obs_a: int, obs_b: int, result: dict):
    """Store a classified pair in memory.contradictions."""
    conn = get_connection(config)
    cur = conn.cursor()
    try:
        cur.execute("""
            INSERT INTO memory.contradictions
                (observation_a, observation_b, relationship, confidence,
                 reasoning, model_used)
            VALUES (%s, %s, %s, %s, %s, %s)
            ON CONFLICT (observation_a, observation_b) DO UPDATE SET
                relationship = EXCLUDED.relationship,
                confidence = EXCLUDED.confidence,
                reasoning = EXCLUDED.reasoning,
                model_used = EXCLUDED.model_used,
                detected_at = NOW()
        """, (obs_a, obs_b, result["relationship"],
              result["confidence"], result.get("reasoning", ""),
              result.get("model_used", "")))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()
```

**Step 4: Run tests**

Run: `ssh aegis 'cd ~/projects/cognitive-core && python3 -m pytest tests/test_contradictions.py -v'`
Expected: ALL PASS (note: TestClassifyPair will make a real Haiku API call)

**Step 5: Commit**

```bash
git add core/contradictions.py tests/test_contradictions.py
git commit -m "feat: candidate selection and Haiku classification via pgai

Find similar observations by embedding distance, classify relationship
(contradicting/superseding/evolving/supporting/neutral) via Haiku.
Full pipeline: embed → find candidates → classify → store."
```

---

### Task 5: Batch Detection and Resolution

**Files:**
- Modify: `tests/test_contradictions.py` (add tests)
- Modify: `core/contradictions.py` (add batch_detect, auto_resolve, get_unresolved, resolve_contradiction)

**Step 1: Add tests**

Append to `tests/test_contradictions.py`:

```python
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
```

**Step 2: Run to verify failure**

Run: `ssh aegis 'cd ~/projects/cognitive-core && python3 -m pytest tests/test_contradictions.py::TestBatchDetect -v'`
Expected: FAIL — batch_detect not defined

**Step 3: Implement batch and resolution functions**

Add to `core/contradictions.py`:

```python
# ---------------------------------------------------------------------------
# Batch detection
# ---------------------------------------------------------------------------

def batch_detect(config: dict, limit: int = 0) -> dict:
    """Detect contradictions across unexamined observation pairs.

    Embeds unembedded observations first, then runs detection for
    observations that haven't been fully checked yet.
    """
    if limit <= 0:
        limit = config["contradictions"]["max_batch_size"]

    # First ensure observations are embedded
    batch_embed_observations(config, limit=limit * 2)

    conn = get_connection(config)
    cur = conn.cursor()

    try:
        # Find observations that haven't been checked yet
        # (not appearing as observation_a in any contradiction pair)
        cur.execute("""
            SELECT o.id FROM identity.observations o
            JOIN identity.observation_embeddings oe ON oe.observation_id = o.id
            WHERE o.status = 'active'
              AND NOT EXISTS (
                  SELECT 1 FROM memory.contradictions c
                  WHERE c.observation_a = o.id OR c.observation_b = o.id
              )
            ORDER BY o.id
            LIMIT %s
        """, (limit,))
        ids = [row[0] for row in cur.fetchall()]
    finally:
        cur.close()
        conn.close()

    total_pairs = 0
    for obs_id in ids:
        result = detect_for_observation(config, obs_id)
        total_pairs += result["classified"]

    return {"processed": len(ids), "total_pairs": total_pairs}


# ---------------------------------------------------------------------------
# Resolution
# ---------------------------------------------------------------------------

def auto_resolve(config: dict) -> dict:
    """Auto-resolve clear-cut contradictions.

    - supporting → dismissed (not a real contradiction)
    - neutral → dismissed (false positive, topics unrelated)
    - superseding with high confidence → resolved, mark old observation superseded
    """
    threshold = config["contradictions"]["auto_resolve_confidence"]
    conn = get_connection(config)
    cur = conn.cursor()

    try:
        # Dismiss supporting and neutral
        cur.execute("""
            UPDATE memory.contradictions
            SET status = 'dismissed', resolved_at = NOW(),
                resolution = 'Auto-dismissed: relationship is ' || relationship
            WHERE status = 'unresolved'
              AND relationship IN ('supporting', 'neutral')
            RETURNING id
        """)
        dismissed = len(cur.fetchall())

        # Resolve high-confidence superseding
        cur.execute("""
            SELECT id, observation_a, observation_b, confidence
            FROM memory.contradictions
            WHERE status = 'unresolved'
              AND relationship = 'superseding'
              AND confidence >= %s
        """, (threshold,))
        superseding_rows = cur.fetchall()

        resolved = 0
        for row in superseding_rows:
            c_id, obs_a, obs_b = row[0], row[1], row[2]
            # The newer observation supersedes the older
            # obs_a < obs_b by constraint, but check created_at to determine which is newer
            cur.execute("""
                SELECT id, created_at FROM identity.observations
                WHERE id IN (%s, %s) ORDER BY created_at DESC
            """, (obs_a, obs_b))
            obs_rows = cur.fetchall()
            if len(obs_rows) == 2:
                newer_id = obs_rows[0][0]
                older_id = obs_rows[1][0]
                # Mark older as superseded
                cur.execute("""
                    UPDATE identity.observations
                    SET status = 'superseded', superseded_by = %s
                    WHERE id = %s AND status = 'active'
                """, (newer_id, older_id))
                cur.execute("""
                    UPDATE memory.contradictions
                    SET status = 'resolved', resolved_at = NOW(),
                        resolution = 'Auto-resolved: observation ' || %s || ' superseded by ' || %s
                    WHERE id = %s
                """, (str(older_id), str(newer_id), c_id))
                resolved += 1

        conn.commit()
        return {"dismissed": dismissed, "resolved": resolved}

    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()


def get_unresolved(config: dict, limit: int = 20) -> list[dict]:
    """Fetch unresolved contradictions for EI review."""
    conn = get_connection(config)
    cur = conn.cursor()

    try:
        cur.execute("""
            SELECT
                c.id, c.observation_a, c.observation_b,
                c.relationship, c.confidence, c.reasoning,
                c.status, c.detected_at,
                oa.title AS title_a, oa.body AS body_a,
                ob.title AS title_b, ob.body AS body_b
            FROM memory.contradictions c
            JOIN identity.observations oa ON oa.id = c.observation_a
            JOIN identity.observations ob ON ob.id = c.observation_b
            WHERE c.status = 'unresolved'
            ORDER BY
                CASE c.relationship
                    WHEN 'contradicting' THEN 1
                    WHEN 'evolving' THEN 2
                    WHEN 'superseding' THEN 3
                    ELSE 4
                END,
                c.confidence DESC
            LIMIT %s
        """, (limit,))

        return [
            {
                "id": row[0],
                "observation_a": {"id": row[1], "title": row[8], "body": row[9]},
                "observation_b": {"id": row[2], "title": row[10], "body": row[11]},
                "relationship": row[3],
                "confidence": float(row[4]),
                "reasoning": row[5],
                "status": row[6],
                "detected_at": str(row[7]),
            }
            for row in cur.fetchall()
        ]

    finally:
        cur.close()
        conn.close()


def resolve_contradiction(
    config: dict,
    contradiction_id: int,
    resolution: str,
) -> dict:
    """Record EI resolution for a contradiction."""
    conn = get_connection(config)
    cur = conn.cursor()

    try:
        cur.execute("""
            UPDATE memory.contradictions
            SET status = 'resolved', resolution = %s, resolved_at = NOW()
            WHERE id = %s
            RETURNING id, status
        """, (resolution, contradiction_id))
        row = cur.fetchone()
        conn.commit()

        if not row:
            return {"error": f"Contradiction {contradiction_id} not found"}
        return {"id": row[0], "status": row[1], "resolution": resolution}

    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()
```

**Step 4: Run all tests**

Run: `ssh aegis 'cd ~/projects/cognitive-core && python3 -m pytest tests/test_contradictions.py -v'`
Expected: ALL PASS

**Step 5: Commit**

```bash
git add core/contradictions.py tests/test_contradictions.py
git commit -m "feat: batch detection and EI-driven resolution

Batch scan unexamined observations. Auto-resolve supporting/neutral
(dismissed) and high-confidence superseding. EI reviews contradicting
and evolving pairs."
```

---

### Task 6: MCP Tools

**Files:**
- Modify: `server.py`
- Modify: `tests/test_server.py`

**Step 1: Add imports and tools to server.py**

Add import:
```python
from core.contradictions import (
    detect_for_observation as _detect_for_observation,
    batch_detect as _batch_detect,
    get_unresolved as _get_unresolved,
    auto_resolve as _auto_resolve,
    resolve_contradiction as _resolve_contradiction,
    batch_embed_observations as _batch_embed_observations,
)
```

Add new section after Phase 2.1:
```python
# =============================================================================
# Phase 2.2: Contradiction Detection
# =============================================================================

@mcp.tool()
def detect_contradictions(
    observation_id: int = 0,
    batch: bool = False,
    limit: int = 50,
) -> dict:
    """Detect contradictions between identity observations.

    Finds observations that contradict, supersede, or represent evolution
    from existing observations. Uses embedding similarity to find candidates
    and Haiku to classify relationships.

    Args:
        observation_id: Check this specific observation (ignored if batch=True)
        batch: If True, scan unexamined observations up to limit
        limit: Max observations to process in batch mode
    """
    if batch:
        return _batch_detect(CONFIG, limit=limit)
    if observation_id <= 0:
        return {"error": "Provide observation_id or set batch=True"}
    return _detect_for_observation(CONFIG, observation_id)


@mcp.tool()
def contradiction_overview(
    status: str = "unresolved",
    limit: int = 20,
    auto_resolve_first: bool = False,
) -> dict:
    """View detected contradictions and optionally auto-resolve clear cases.

    Shows contradictions prioritised by severity: contradicting first,
    then evolving, then superseding. Use auto_resolve_first to dismiss
    supporting/neutral pairs and resolve high-confidence superseding before
    viewing remaining issues.

    Args:
        status: Filter by status ('unresolved', 'resolved', 'dismissed')
        limit: Maximum contradictions to return
        auto_resolve_first: If True, run auto-resolution before returning results
    """
    if auto_resolve_first:
        auto_result = _auto_resolve(CONFIG)
    else:
        auto_result = None

    results = _get_unresolved(CONFIG, limit=limit)
    response = {"status_filter": status, "count": len(results), "contradictions": results}
    if auto_result:
        response["auto_resolved"] = auto_result
    return response
```

Update module docstring to include new tools.
Update `tests/test_server.py` expected tool count.

**Step 2: Run tests**

Run: `ssh aegis 'cd ~/projects/cognitive-core && python3 -m pytest tests/ -v --tb=short 2>&1 | tail -20'`
Expected: ALL PASS

**Step 3: Commit**

```bash
git add server.py tests/test_server.py
git commit -m "feat: detect_contradictions and contradiction_overview MCP tools"
```

---

### Task 7: Session Start Integration

**Files:**
- Modify: `core/context.py`
- Modify: `tests/test_context.py`

**Step 1: Add unresolved contradictions to session_start output**

In `core/context.py`, add import at top:
```python
from core.contradictions import get_unresolved
```

In the `session_start` function, before the return statement, add:
```python
# Any unresolved contradictions I should know about?
unresolved_contradictions = _get_unresolved_for_session(config)
```

Add the result to the return dict:
```python
"unresolved_contradictions": unresolved_contradictions,
```

Add helper function:
```python
def _get_unresolved_for_session(config: dict) -> list[dict]:
    """Get unresolved contradictions for session briefing. Graceful if table doesn't exist."""
    try:
        return get_unresolved(config, limit=5)
    except Exception:
        return []
```

**Step 2: Run context tests**

Run: `ssh aegis 'cd ~/projects/cognitive-core && python3 -m pytest tests/test_context.py -v'`
Expected: ALL PASS (existing tests should still pass, new field is additive)

**Step 3: Commit**

```bash
git add core/context.py
git commit -m "feat: surface unresolved contradictions at session start

Session briefing now includes up to 5 unresolved contradictions,
prioritised by severity. Graceful fallback if table doesn't exist."
```

---

### Task 8: Initial Batch Run + Push

**Step 1: Embed all active observations**

```python
from core.config import load_config
from core.contradictions import batch_embed_observations
config = load_config()
r = batch_embed_observations(config, limit=900)
print(f"Embedded: {r['embedded']}, Skipped: {r['skipped']}")
```

Expected: ~838 observations embedded

**Step 2: Run batch detection**

```python
from core.contradictions import batch_detect
r = batch_detect(config, limit=50)
print(f"Processed: {r['processed']}, Pairs found: {r['total_pairs']}")
```

Expected: Some observations processed, classification pairs found

**Step 3: Auto-resolve clear cases**

```python
from core.contradictions import auto_resolve
r = auto_resolve(config)
print(f"Dismissed: {r['dismissed']}, Resolved: {r['resolved']}")
```

**Step 4: Review what's left**

```python
from core.contradictions import get_unresolved
for c in get_unresolved(config, limit=10):
    print(f"  [{c['relationship']}] {c['confidence']:.2f}: {c['observation_a']['title']} vs {c['observation_b']['title']}")
```

**Step 5: Run full test suite**

Run: `ssh aegis 'cd ~/projects/cognitive-core && python3 -m pytest tests/ -v'`
Expected: ALL PASS

**Step 6: Push**

```bash
git push origin main
```
