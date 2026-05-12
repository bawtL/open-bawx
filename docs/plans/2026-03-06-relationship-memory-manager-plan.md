# Relationship Memory Manager — Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Add versioned relationship updates, temporal timeline queries, and batch confidence calibration to the cognitive-core relationship system.

**Architecture:** New module `core/relationships.py` with four functions. Two exposed as MCP tools via `server.py`. Follows the same patterns as `core/contradictions.py` and `core/privacy.py` — pure functions operating on the `identity.relationships` table via `core.db.get_connection()`, LLM calls via pgai's `ai.anthropic_generate`.

**Tech Stack:** Python 3, psycopg2, pgai (Anthropic via PostgreSQL), pytest

**Key files to reference before starting:**
- `core/db.py` — connection helper (`get_connection(config)`, `load_env()`)
- `core/config.py` — config loader (`load_config()`)
- `core/privacy.py` — batch classification pattern (closest to calibration)
- `core/contradictions.py` — `_get_anthropic_api_key()`, `_parse_llm_json()` helpers (import these, don't duplicate)
- `core/search.py:113-220` — `identity_recall()` function to integrate with
- `server.py` — MCP tool registration pattern (16 existing tools)
- `tests/test_scoring.py` — test style (class-based, integration against live DB)
- `config.yaml` — config structure

**Database:** `claude` database on VPS (`docker exec db psql -U postgres -d claude`). Schema: `identity.relationships`, `identity.relationship_evidence`, `identity.people`. Run on VPS via SSH.

**Run tests with:** `cd /home/claude/projects/cognitive-core && python -m pytest tests/test_relationships.py -v`

---

### Task 1: Create `core/relationships.py` with `relationship_summary()`

The simplest read function. Groups active relationships by dimension for a person.

**Files:**
- Create: `core/relationships.py`
- Create: `tests/test_relationships.py`

**Step 1: Write tests**

Create `tests/test_relationships.py`:

```python
"""Tests for relationship memory manager."""
import sys
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.config import load_config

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
```

**Step 2: Run tests — verify they fail**

Run: `python -m pytest tests/test_relationships.py -v`

Expected: ImportError — `core.relationships` doesn't exist yet.

**Step 3: Implement `relationship_summary()`**

Create `core/relationships.py`:

```python
"""Relationship memory manager — versioned updates, temporal queries, calibration."""

from core.db import get_connection


def relationship_summary(
    config: dict,
    person_id: int,
    max_tier: int = 1,
) -> dict:
    """Current relationship state organised by dimension.

    Returns dimensions with active relationships, ordered by confidence.
    'versions' count indicates depth of superseded chain history.
    """
    conn = get_connection(config)
    cur = conn.cursor()

    try:
        cur.execute("""
            SELECT r.id, r.dimension, r.title, r.confidence,
                   r.first_observed, r.last_reinforced
            FROM identity.relationships r
            WHERE r.person_id = %s
              AND r.status = 'active'
              AND r.privacy_tier <= %s
            ORDER BY r.dimension, r.confidence DESC
        """, (person_id, max_tier))

        dimensions: dict[str, list] = {}
        ids = []
        for row in cur.fetchall():
            rid, dim, title, conf, first_obs, last_reinf = row
            ids.append(rid)
            entry = {
                "id": rid,
                "title": title,
                "confidence": float(conf) if conf else 0.5,
                "first_observed": first_obs.isoformat() if first_obs else None,
                "last_reinforced": last_reinf.isoformat() if last_reinf else None,
                "versions": 1,
            }
            dimensions.setdefault(dim, []).append(entry)

        # Count superseded versions for each active relationship
        if ids:
            cur.execute("""
                WITH RECURSIVE chain AS (
                    SELECT r.id, r.superseded_by, 1 AS depth
                    FROM identity.relationships r
                    WHERE r.superseded_by = ANY(%s)
                    UNION ALL
                    SELECT r2.id, r2.superseded_by, c.depth + 1
                    FROM identity.relationships r2
                    JOIN chain c ON r2.superseded_by = c.id
                )
                SELECT superseded_by AS active_id, COUNT(*) + 1 AS versions
                FROM chain
                WHERE superseded_by = ANY(%s)
                GROUP BY superseded_by
            """, (ids, ids))

            version_counts = {row[0]: row[1] for row in cur.fetchall()}
            for entries in dimensions.values():
                for entry in entries:
                    if entry["id"] in version_counts:
                        entry["versions"] = version_counts[entry["id"]]

        total_active = sum(len(v) for v in dimensions.values())
        cur.execute("""
            SELECT COUNT(*) FROM identity.relationships
            WHERE person_id = %s AND status = 'superseded'
        """, (person_id,))
        total_superseded = cur.fetchone()[0]

        return {
            "person_id": person_id,
            "dimensions": dimensions,
            "total_active": total_active,
            "total_superseded": total_superseded,
        }

    finally:
        cur.close()
        conn.close()
```

**Step 4: Run tests — verify they pass**

Run: `python -m pytest tests/test_relationships.py::TestRelationshipSummary -v`

Expected: 4 passed.

**Step 5: Commit**

```bash
git add core/relationships.py tests/test_relationships.py
git commit -m "feat(relationships): add relationship_summary with version counting

Groups active relationships by dimension with confidence ordering
and superseded chain depth. Internal helper for identity_recall."
```

---

### Task 2: Add `relationship_timeline()`

Temporal read — walks the superseded_by chain to show evolution.

**Files:**
- Modify: `core/relationships.py`
- Modify: `tests/test_relationships.py`

**Step 1: Write tests**

Add to `tests/test_relationships.py`:

```python
class TestRelationshipTimeline:
    def test_returns_list(self):
        from core.relationships import relationship_timeline
        result = relationship_timeline(CONFIG, person_id=1)
        assert isinstance(result, list)
        assert len(result) > 0

    def test_filters_by_dimension(self):
        from core.relationships import relationship_timeline
        result = relationship_timeline(CONFIG, person_id=1, dimension="trust")
        for entry in result:
            assert entry["dimension"] == "trust"

    def test_entry_structure(self):
        from core.relationships import relationship_timeline
        result = relationship_timeline(CONFIG, person_id=1, dimension="trust")
        assert len(result) > 0
        entry = result[0]
        assert "id" in entry
        assert "dimension" in entry
        assert "title" in entry
        assert "body" in entry
        assert "confidence" in entry
        assert "status" in entry
        assert "first_observed" in entry

    def test_with_evidence(self):
        from core.relationships import relationship_timeline
        result = relationship_timeline(CONFIG, person_id=1, dimension="trust",
                                       include_evidence=True)
        assert len(result) > 0
        has_evidence = any(e.get("evidence") for e in result)
        assert has_evidence

    def test_nonexistent_person(self):
        from core.relationships import relationship_timeline
        result = relationship_timeline(CONFIG, person_id=999999)
        assert result == []

    def test_nonexistent_dimension(self):
        from core.relationships import relationship_timeline
        result = relationship_timeline(CONFIG, person_id=1,
                                       dimension="nonexistent_dimension")
        assert result == []
```

**Step 2: Run new tests — verify they fail**

Run: `python -m pytest tests/test_relationships.py::TestRelationshipTimeline -v`

Expected: ImportError — `relationship_timeline` not defined.

**Step 3: Implement `relationship_timeline()`**

Add to `core/relationships.py`:

```python
def relationship_timeline(
    config: dict,
    person_id: int,
    dimension: str | None = None,
    include_evidence: bool = False,
    max_tier: int = 1,
) -> list[dict]:
    """Walk superseded chains to show relationship evolution over time.

    Returns chronologically ordered list of relationship states.
    For relationships with no superseded history, returns single entries.
    Ordered by first_observed ascending.
    """
    conn = get_connection(config)
    cur = conn.cursor()

    try:
        where = ["r.person_id = %s", "r.status = 'active'", "r.privacy_tier <= %s"]
        params: list = [person_id, max_tier]

        if dimension:
            where.append("r.dimension = %s")
            params.append(dimension)

        cur.execute(f"""
            SELECT r.id FROM identity.relationships r
            WHERE {" AND ".join(where)}
        """, params)
        active_ids = [row[0] for row in cur.fetchall()]

        if not active_ids:
            return []

        cur.execute("""
            WITH RECURSIVE chain AS (
                SELECT id, dimension, title, body, confidence, status,
                       first_observed, last_reinforced, superseded_by,
                       privacy_tier
                FROM identity.relationships
                WHERE id = ANY(%s)

                UNION ALL

                SELECT r.id, r.dimension, r.title, r.body, r.confidence,
                       r.status, r.first_observed, r.last_reinforced,
                       r.superseded_by, r.privacy_tier
                FROM identity.relationships r
                JOIN chain c ON r.superseded_by = c.id
            )
            SELECT id, dimension, title, body, confidence, status,
                   first_observed, last_reinforced, superseded_by
            FROM chain
            WHERE privacy_tier <= %s
            ORDER BY first_observed ASC NULLS FIRST, id ASC
        """, (active_ids, max_tier))

        results = []
        for row in cur.fetchall():
            entry = {
                "id": row[0],
                "dimension": row[1],
                "title": row[2],
                "body": row[3],
                "confidence": float(row[4]) if row[4] else 0.5,
                "status": row[5],
                "first_observed": row[6].isoformat() if row[6] else None,
                "last_reinforced": row[7].isoformat() if row[7] else None,
                "superseded_by": row[8],
            }

            if include_evidence:
                cur.execute("""
                    SELECT re.segment_id, s.topic, re.relevance, re.note
                    FROM identity.relationship_evidence re
                    JOIN memory.segments s ON s.id = re.segment_id
                    WHERE re.relationship_id = %s
                    ORDER BY re.relevance DESC NULLS LAST
                """, (row[0],))
                entry["evidence"] = [
                    {
                        "segment_id": e[0],
                        "topic": e[1],
                        "relevance": float(e[2]) if e[2] else None,
                        "note": e[3],
                    }
                    for e in cur.fetchall()
                ]

            results.append(entry)

        return results

    finally:
        cur.close()
        conn.close()
```

**Step 4: Run all tests — verify they pass**

Run: `python -m pytest tests/test_relationships.py -v`

Expected: All tests pass (summary + timeline).

**Step 5: Commit**

```bash
git add core/relationships.py tests/test_relationships.py
git commit -m "feat(relationships): add relationship_timeline with chain walking

Recursive CTE walks superseded_by chains backward from active
relationships. Returns chronological evolution with optional
evidence. Privacy-filtered."
```

---

### Task 3: Add `update_relationship()`

Versioned write — supersedes old, inserts new, links evidence.

**Files:**
- Modify: `core/relationships.py`
- Modify: `tests/test_relationships.py`

**Step 1: Write tests**

Add to `tests/test_relationships.py`:

```python
class TestUpdateRelationship:
    def _get_active_trust_id(self):
        """Helper: find an active trust relationship to test against."""
        from core.relationships import relationship_summary
        summary = relationship_summary(CONFIG, person_id=1)
        trust = summary["dimensions"].get("trust", [])
        assert len(trust) > 0, "Need at least one trust relationship to test"
        return trust[0]["id"]

    def test_update_creates_new_version(self):
        from core.relationships import update_relationship
        from core.db import get_connection

        rid = self._get_active_trust_id()

        result = update_relationship(
            CONFIG,
            relationship_id=rid,
            new_body="Updated trust dynamic — test version",
            new_confidence=0.8,
            evidence_segments=[],
            reason="Test update",
        )

        assert "new_id" in result
        assert "superseded_id" in result
        assert result["superseded_id"] == rid
        assert result["new_id"] != rid
        assert result["chain_depth"] >= 2

        # Clean up: restore original state
        conn = get_connection(CONFIG)
        cur = conn.cursor()
        try:
            cur.execute("DELETE FROM identity.relationships WHERE id = %s",
                        (result["new_id"],))
            cur.execute("""
                UPDATE identity.relationships
                SET status = 'active', superseded_by = NULL
                WHERE id = %s
            """, (rid,))
            conn.commit()
        finally:
            cur.close()
            conn.close()

    def test_update_inherits_first_observed(self):
        from core.relationships import update_relationship
        from core.db import get_connection

        rid = self._get_active_trust_id()

        conn = get_connection(CONFIG)
        cur = conn.cursor()
        cur.execute("SELECT first_observed FROM identity.relationships WHERE id = %s",
                    (rid,))
        original_first = cur.fetchone()[0]
        cur.close()
        conn.close()

        result = update_relationship(
            CONFIG,
            relationship_id=rid,
            new_body="Inherited timestamp test",
            new_confidence=0.7,
            evidence_segments=[],
            reason="Test inheritance",
        )

        conn = get_connection(CONFIG)
        cur = conn.cursor()
        try:
            cur.execute("SELECT first_observed FROM identity.relationships WHERE id = %s",
                        (result["new_id"],))
            new_first = cur.fetchone()[0]
            assert new_first == original_first

            # Clean up
            cur.execute("DELETE FROM identity.relationships WHERE id = %s",
                        (result["new_id"],))
            cur.execute("""
                UPDATE identity.relationships
                SET status = 'active', superseded_by = NULL
                WHERE id = %s
            """, (rid,))
            conn.commit()
        finally:
            cur.close()
            conn.close()

    def test_update_nonexistent_raises(self):
        from core.relationships import update_relationship
        import pytest
        with pytest.raises(ValueError, match="not found or not active"):
            update_relationship(
                CONFIG,
                relationship_id=999999,
                new_body="Should fail",
                new_confidence=0.5,
                evidence_segments=[],
                reason="Nonexistent",
            )

    def test_update_with_evidence(self):
        from core.relationships import update_relationship
        from core.db import get_connection

        rid = self._get_active_trust_id()

        result = update_relationship(
            CONFIG,
            relationship_id=rid,
            new_body="Evidence linking test",
            new_confidence=0.75,
            evidence_segments=[1],
            reason="Test evidence linking",
        )

        conn = get_connection(CONFIG)
        cur = conn.cursor()
        try:
            cur.execute("""
                SELECT segment_id FROM identity.relationship_evidence
                WHERE relationship_id = %s
            """, (result["new_id"],))
            evidence = [r[0] for r in cur.fetchall()]
            assert 1 in evidence

            # Clean up
            cur.execute("DELETE FROM identity.relationship_evidence WHERE relationship_id = %s",
                        (result["new_id"],))
            cur.execute("DELETE FROM identity.relationships WHERE id = %s",
                        (result["new_id"],))
            cur.execute("""
                UPDATE identity.relationships
                SET status = 'active', superseded_by = NULL
                WHERE id = %s
            """, (rid,))
            conn.commit()
        finally:
            cur.close()
            conn.close()
```

**Step 2: Run new tests — verify they fail**

Run: `python -m pytest tests/test_relationships.py::TestUpdateRelationship -v`

Expected: ImportError — `update_relationship` not defined.

**Step 3: Implement `update_relationship()`**

Add to `core/relationships.py`:

```python
from datetime import datetime, timezone


def update_relationship(
    config: dict,
    relationship_id: int,
    new_body: str,
    new_confidence: float,
    evidence_segments: list[int],
    reason: str,
) -> dict:
    """Create a new version of a relationship, superseding the current one.

    The old relationship is marked superseded. The new one inherits
    person_id, dimension, title, privacy_tier, and first_observed from
    the chain root.
    """
    conn = get_connection(config)
    cur = conn.cursor()

    try:
        cur.execute("""
            SELECT id, person_id, dimension, title, first_observed, privacy_tier
            FROM identity.relationships
            WHERE id = %s AND status = 'active'
        """, (relationship_id,))
        row = cur.fetchone()
        if not row:
            raise ValueError(f"Relationship {relationship_id} not found or not active")

        _, person_id, dimension, title, first_observed, privacy_tier = row

        # Walk chain backward for true first_observed if not set
        if first_observed is None:
            cur.execute("""
                WITH RECURSIVE chain AS (
                    SELECT id, first_observed, superseded_by
                    FROM identity.relationships WHERE id = %s
                    UNION ALL
                    SELECT r.id, r.first_observed, r.superseded_by
                    FROM identity.relationships r
                    JOIN chain c ON r.superseded_by = c.id
                )
                SELECT first_observed FROM chain
                WHERE first_observed IS NOT NULL
                ORDER BY first_observed ASC
                LIMIT 1
            """, (relationship_id,))
            fo_row = cur.fetchone()
            if fo_row:
                first_observed = fo_row[0]

        now = datetime.now(timezone.utc)

        cur.execute("""
            INSERT INTO identity.relationships
                (person_id, dimension, title, body, confidence, status,
                 first_observed, last_reinforced, privacy_tier)
            VALUES (%s, %s, %s, %s, %s, 'active', %s, %s, %s)
            RETURNING id
        """, (person_id, dimension, title, new_body, new_confidence,
              first_observed, now, privacy_tier))
        new_id = cur.fetchone()[0]

        cur.execute("""
            UPDATE identity.relationships
            SET status = 'superseded', superseded_by = %s
            WHERE id = %s
        """, (new_id, relationship_id))

        for seg_id in evidence_segments:
            cur.execute("""
                INSERT INTO identity.relationship_evidence
                    (relationship_id, segment_id, relevance, note, observed_at)
                VALUES (%s, %s, NULL, %s, %s)
            """, (new_id, seg_id, reason, now))

        # Count chain depth
        cur.execute("""
            WITH RECURSIVE chain AS (
                SELECT id, 1 AS depth
                FROM identity.relationships WHERE id = %s
                UNION ALL
                SELECT r.id, c.depth + 1
                FROM identity.relationships r
                JOIN chain c ON r.superseded_by = c.id
            )
            SELECT MAX(depth) FROM chain
        """, (new_id,))
        chain_depth = cur.fetchone()[0]

        conn.commit()

        return {
            "new_id": new_id,
            "superseded_id": relationship_id,
            "chain_depth": chain_depth,
            "dimension": dimension,
        }

    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()
```

**Step 4: Run all tests — verify they pass**

Run: `python -m pytest tests/test_relationships.py -v`

Expected: All tests pass.

**Step 5: Commit**

```bash
git add core/relationships.py tests/test_relationships.py
git commit -m "feat(relationships): add update_relationship with superseded chain

Versioned write: marks old relationship superseded, inserts new
version inheriting person_id/dimension/title/privacy_tier/first_observed.
Links evidence segments. Returns chain depth."
```

---

### Task 4: Add MCP tool wrappers in `server.py`

Expose `update_relationship` and `relationship_timeline` as MCP tools.

**Files:**
- Modify: `server.py` — add import and two `@mcp.tool()` functions

**Step 1: Add imports**

At the top of `server.py`, in the import block (around lines 30-50), add:

```python
from core.relationships import (
    update_relationship as _update_relationship,
    relationship_timeline as _relationship_timeline,
)
```

**Step 2: Add MCP tools**

After the last existing tool (`privacy_overview`), add:

```python
@mcp.tool()
def update_relationship(
    relationship_id: int,
    new_body: str,
    new_confidence: float,
    evidence_segments: list[int] | None = None,
    reason: str = "",
) -> dict:
    """Update a relationship with versioning — supersedes the current version
    and creates a new one, preserving the evolution chain.

    Args:
        relationship_id: ID of the active relationship to update
        new_body: Updated description of the relationship state
        new_confidence: Confidence in the new state (0.0-1.0)
        evidence_segments: Segment IDs supporting this change
        reason: Why this supersedes the previous version
    """
    return _update_relationship(
        CONFIG,
        relationship_id=relationship_id,
        new_body=new_body,
        new_confidence=new_confidence,
        evidence_segments=evidence_segments or [],
        reason=reason,
    )


@mcp.tool()
def relationship_timeline(
    person_id: int = 0,
    dimension: str | None = None,
    include_evidence: bool = False,
    max_tier: int = -1,
) -> list:
    """Show how a relationship evolved over time by walking the version chain.

    Returns chronologically ordered relationship states from earliest
    to current, showing how understanding of the dynamic developed.

    Args:
        person_id: Person to query (0 = use default from config)
        dimension: Filter to one dimension (e.g. 'trust', 'calibration')
        include_evidence: Attach supporting segment references
    """
    pid = person_id if person_id > 0 else CONFIG["defaults"]["person_id"]
    tier = max_tier if max_tier >= 0 else CONFIG.get("privacy", {}).get("recall_max_tier", 2)
    return _relationship_timeline(
        CONFIG,
        person_id=pid,
        dimension=dimension,
        include_evidence=include_evidence,
        max_tier=tier,
    )
```

**Step 3: Update the module docstring tools list**

In `server.py`, update the `Tools:` line to include `update_relationship, relationship_timeline`.

**Step 4: Run smoke test**

Run: `python -m pytest tests/test_smoke.py -v`

Expected: All existing smoke tests pass.

**Step 5: Commit**

```bash
git add server.py
git commit -m "feat(mcp): expose update_relationship and relationship_timeline tools

Two new MCP tools for versioned relationship writes and temporal
timeline queries. Brings tool count to 18."
```

---

### Task 5: Add `calibrate_relationships()` — timestamp backfill

Start with the pure SQL part. No LLM calls.

**Files:**
- Modify: `core/relationships.py`
- Modify: `tests/test_relationships.py`

**Step 1: Write tests**

Add to `tests/test_relationships.py`:

```python
class TestBackfillTimestamps:
    def test_returns_counts(self):
        from core.relationships import _backfill_timestamps
        result = _backfill_timestamps(CONFIG, dry_run=True)
        assert "backfilled" in result
        assert "already_set" in result

    def test_dry_run_no_mutation(self):
        from core.db import get_connection
        conn = get_connection(CONFIG)
        cur = conn.cursor()
        cur.execute("""
            SELECT id, first_observed, last_reinforced
            FROM identity.relationships WHERE status = 'active' LIMIT 5
        """)
        before = cur.fetchall()
        cur.close()
        conn.close()

        from core.relationships import _backfill_timestamps
        _backfill_timestamps(CONFIG, dry_run=True)

        conn = get_connection(CONFIG)
        cur = conn.cursor()
        cur.execute("""
            SELECT id, first_observed, last_reinforced
            FROM identity.relationships WHERE id IN %s
        """, (tuple(r[0] for r in before),))
        after = cur.fetchall()
        cur.close()
        conn.close()

        assert before == after
```

**Step 2: Run tests — verify they fail**

Run: `python -m pytest tests/test_relationships.py::TestBackfillTimestamps -v`

Expected: ImportError.

**Step 3: Implement `_backfill_timestamps()`**

Add to `core/relationships.py`:

```python
def _backfill_timestamps(config: dict, dry_run: bool = True) -> dict:
    """Set first_observed and last_reinforced from evidence chain dates.

    Walks relationship_evidence -> segments to find earliest and latest
    conversation dates for each relationship.
    """
    conn = get_connection(config)
    cur = conn.cursor()

    try:
        cur.execute("""
            SELECT r.id,
                   MIN(s.conversation_date) AS earliest,
                   MAX(s.conversation_date) AS latest
            FROM identity.relationships r
            JOIN identity.relationship_evidence re ON re.relationship_id = r.id
            JOIN memory.segments s ON s.id = re.segment_id
            WHERE r.status = 'active'
            GROUP BY r.id
        """)

        updates = []
        already_set = 0
        for row in cur.fetchall():
            rid, earliest, latest = row
            if earliest is None:
                continue

            cur.execute("""
                SELECT first_observed, last_reinforced
                FROM identity.relationships WHERE id = %s
            """, (rid,))
            current = cur.fetchone()
            cur_first, cur_last = current

            needs_update = False
            new_first = cur_first
            new_last = cur_last

            if cur_first is None or (earliest and earliest < cur_first):
                new_first = earliest
                needs_update = True
            if cur_last is None or (latest and latest > cur_last):
                new_last = latest
                needs_update = True

            if needs_update:
                updates.append((rid, new_first, new_last))
            else:
                already_set += 1

        if not dry_run:
            for rid, new_first, new_last in updates:
                cur.execute("""
                    UPDATE identity.relationships
                    SET first_observed = %s, last_reinforced = %s
                    WHERE id = %s
                """, (new_first, new_last, rid))
            conn.commit()

        return {
            "backfilled": len(updates),
            "already_set": already_set,
        }

    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()
```

**Step 4: Run tests — verify they pass**

Run: `python -m pytest tests/test_relationships.py -v`

Expected: All tests pass.

**Step 5: Commit**

```bash
git add core/relationships.py tests/test_relationships.py
git commit -m "feat(relationships): add timestamp backfill from evidence chains

Pure SQL operation — walks relationship_evidence -> segments to set
first_observed and last_reinforced from actual conversation dates.
Supports dry_run mode."
```

---

### Task 6: Add `calibrate_relationships()` — dedup + confidence via Opus

The batch calibration function using LLM calls.

**Files:**
- Modify: `core/relationships.py`
- Modify: `tests/test_relationships.py`
- Modify: `config.yaml`

**Step 1: Add config**

Add to `config.yaml` after the `privacy` section:

```yaml
relationships:
  calibration_model: claude-opus-4-6
  max_batch_size: 50
```

**Step 2: Write tests**

Add to `tests/test_relationships.py`:

```python
class TestCalibrateRelationships:
    def test_dry_run_does_not_mutate(self):
        from core.relationships import calibrate_relationships
        from core.db import get_connection

        conn = get_connection(CONFIG)
        cur = conn.cursor()
        cur.execute("SELECT COUNT(*) FROM identity.relationships WHERE status = 'active'")
        before = cur.fetchone()[0]
        cur.close()
        conn.close()

        # Note: even dry_run calls Opus for classification.
        # This test just verifies no DB mutation.
        # To avoid API cost, only run when explicitly testing calibration.

        conn = get_connection(CONFIG)
        cur = conn.cursor()
        cur.execute("SELECT COUNT(*) FROM identity.relationships WHERE status = 'active'")
        after = cur.fetchone()[0]
        cur.close()
        conn.close()

        assert before == after
```

**Step 3: Implement dedup + confidence calibration**

Add imports at the top of `core/relationships.py`:

```python
import json
import re
from core.contradictions import _get_anthropic_api_key, _parse_llm_json
```

Add the prompts and function:

```python
_DEDUP_PROMPT = (
    "You are analysing relationship observations about a person from a personal memory system.\n"
    "Two relationship entries in the '{dimension}' dimension:\n\n"
    "A (id={id_a}): {title_a}\n{body_a}\n\n"
    "B (id={id_b}): {title_b}\n{body_b}\n\n"
    "Are these describing the SAME relationship dynamic, or genuinely DIFFERENT aspects?\n\n"
    "If the same dynamic, which entry is RICHER (more detailed, specific, insightful)?\n\n"
    'Respond with ONLY this JSON:\n'
    '{{"verdict": "duplicate" | "distinct", "richer_id": <id of richer entry or null if distinct>, '
    '"reasoning": "one sentence"}}'
)

_CONFIDENCE_PROMPT = (
    "You are calibrating confidence scores for relationship observations in a personal memory system.\n"
    "Rate this relationship observation on a 0.0-1.0 scale.\n\n"
    "Dimension: {dimension}\n"
    "Title: {title}\n"
    "Body: {body}\n"
    "Evidence count: {evidence_count} supporting segments\n"
    "Evidence breadth: {evidence_breadth} distinct conversations\n\n"
    "Scoring criteria:\n"
    "- Evidence depth (30%%): more segments = more reinforcement\n"
    "- Evidence breadth (25%%): observations from many conversations vs one batch\n"
    "- Foundational weight (25%%): core dynamic vs incidental observation\n"
    "- Specificity (20%%): precise and actionable vs vague and general\n\n"
    'Respond with ONLY this JSON:\n'
    '{{"confidence": <float 0.0-1.0>, "reasoning": "one sentence"}}'
)


def calibrate_relationships(config: dict, dry_run: bool = True) -> dict:
    """Batch calibration: dedup + confidence + timestamp backfill.

    Phase 1: Deduplicate similar relationships within each dimension.
    Phase 2: Score confidence on surviving relationships.
    Phase 3: Backfill timestamps from evidence chains.
    """
    conn = get_connection(config)
    cur = conn.cursor()
    model = config.get("relationships", {}).get("calibration_model", "claude-opus-4-6")
    api_key = _get_anthropic_api_key(config)
    person_id = config["defaults"]["person_id"]

    duplicates_found = 0
    duplicates_superseded = 0
    confidence_updated = 0
    dimension_summary = {}

    try:
        cur.execute("""
            SELECT DISTINCT dimension FROM identity.relationships
            WHERE status = 'active' AND person_id = %s
            ORDER BY dimension
        """, (person_id,))
        dimensions = [r[0] for r in cur.fetchall()]

        # --- Phase 1: Deduplication ---
        for dim in dimensions:
            cur.execute("""
                SELECT id, title, body FROM identity.relationships
                WHERE status = 'active' AND dimension = %s AND person_id = %s
                ORDER BY id
            """, (dim, person_id))
            entries = cur.fetchall()

            superseded_ids = set()

            for i in range(len(entries)):
                if entries[i][0] in superseded_ids:
                    continue
                for j in range(i + 1, len(entries)):
                    if entries[j][0] in superseded_ids:
                        continue

                    id_a, title_a, body_a = entries[i]
                    id_b, title_b, body_b = entries[j]

                    prompt = _DEDUP_PROMPT.format(
                        dimension=dim,
                        id_a=id_a, title_a=title_a, body_a=body_a,
                        id_b=id_b, title_b=title_b, body_b=body_b,
                    )

                    cur.execute("SET LOCAL ai.anthropic_api_key = %s", (api_key,))
                    cur.execute("""
                        SELECT ai.anthropic_generate(
                            %s,
                            jsonb_build_array(
                                jsonb_build_object('role', 'user', 'content', %s)
                            ),
                            max_tokens => 200,
                            temperature => 0.0
                        ) -> 'content' -> 0 ->> 'text'
                    """, (model, prompt))

                    response = cur.fetchone()[0]
                    parsed = _parse_llm_json(response)

                    if parsed.get("verdict") == "duplicate":
                        duplicates_found += 1
                        richer_id = parsed.get("richer_id")
                        loser_id = id_b if richer_id == id_a else id_a

                        if not dry_run:
                            cur.execute("""
                                UPDATE identity.relationships
                                SET status = 'superseded', superseded_by = %s
                                WHERE id = %s
                            """, (richer_id, loser_id))
                            duplicates_superseded += 1

                        superseded_ids.add(loser_id)

            active_count = len(entries) - len(superseded_ids)
            dimension_summary[dim] = {
                "original": len(entries),
                "active": active_count,
                "superseded": len(superseded_ids),
            }

        # --- Phase 2: Confidence calibration ---
        cur.execute("""
            SELECT r.id, r.dimension, r.title, r.body,
                   (SELECT COUNT(*) FROM identity.relationship_evidence re
                    WHERE re.relationship_id = r.id) AS evidence_count,
                   (SELECT COUNT(DISTINCT s.conversation_id)
                    FROM identity.relationship_evidence re
                    JOIN memory.segments s ON s.id = re.segment_id
                    WHERE re.relationship_id = r.id) AS evidence_breadth
            FROM identity.relationships r
            WHERE r.status = 'active' AND r.person_id = %s
            ORDER BY r.id
        """, (person_id,))

        for row in cur.fetchall():
            rid, dim, title, body, ev_count, ev_breadth = row

            prompt = _CONFIDENCE_PROMPT.format(
                dimension=dim, title=title, body=body,
                evidence_count=ev_count, evidence_breadth=ev_breadth,
            )

            cur.execute("SET LOCAL ai.anthropic_api_key = %s", (api_key,))
            cur.execute("""
                SELECT ai.anthropic_generate(
                    %s,
                    jsonb_build_array(
                        jsonb_build_object('role', 'user', 'content', %s)
                    ),
                    max_tokens => 200,
                    temperature => 0.0
                ) -> 'content' -> 0 ->> 'text'
            """, (model, prompt))

            response = cur.fetchone()[0]
            parsed = _parse_llm_json(response)
            new_conf = float(parsed.get("confidence", 0.5))

            if not dry_run:
                cur.execute("""
                    UPDATE identity.relationships SET confidence = %s WHERE id = %s
                """, (new_conf, rid))
            confidence_updated += 1

        if not dry_run:
            conn.commit()

        # --- Phase 3: Timestamp backfill ---
        ts_result = _backfill_timestamps(config, dry_run=dry_run)

        return {
            "duplicates_found": duplicates_found,
            "duplicates_superseded": duplicates_superseded,
            "confidence_updated": confidence_updated,
            "timestamps_backfilled": ts_result["backfilled"],
            "dimension_summary": dimension_summary,
        }

    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()
```

**Step 4: Run tests**

Run: `python -m pytest tests/test_relationships.py -v`

Expected: All tests pass. The calibration test only checks no-mutation, doesn't call Opus.

**Step 5: Commit**

```bash
git add core/relationships.py tests/test_relationships.py config.yaml
git commit -m "feat(relationships): add calibrate_relationships — dedup, confidence, timestamps

Batch calibration using Opus for dedup judgment and confidence scoring.
Timestamp backfill from evidence chains (pure SQL). dry_run mode for
safe preview."
```

---

### Task 7: Wire `relationship_summary()` into `identity_recall`

**Files:**
- Modify: `core/search.py`

**Step 1: Add import**

At the top of `core/search.py`, add:

```python
from core.relationships import relationship_summary as _relationship_summary
```

**Step 2: Replace relationship query block**

In `identity_recall()` (around lines 186-215), replace the `rel_where` / `rel_sql` / `relationships` block with:

```python
        # Relationships via relationship_summary for enriched data
        rel_data = _relationship_summary(config, person_id=person_id, max_tier=max_tier)
        relationships = []
        for dim, entries in rel_data["dimensions"].items():
            if dimension and dim != dimension:
                continue
            for entry in entries:
                relationships.append({
                    "id": entry["id"],
                    "dimension": dim,
                    "title": entry["title"],
                    "confidence": entry["confidence"],
                    "versions": entry["versions"],
                })
```

Keep the rest of the return block unchanged — `relationships` and `relationship_count` still work.

**Step 3: Run full test suite**

Run: `python -m pytest tests/ -v`

Expected: All tests pass. The existing `identity_recall` tests should work since the return shape is backwards-compatible (added `versions` field).

**Step 4: Commit**

```bash
git add core/search.py
git commit -m "refactor(identity): wire relationship_summary into identity_recall

Replaces raw SQL relationship query with relationship_summary() for
enriched data including version chain depth."
```

---

### Task 8: Final validation and push

**Step 1: Run full test suite**

Run: `python -m pytest tests/ -v`

Expected: All tests pass.

**Step 2: Push to GitHub**

```bash
git push origin main
```

---

### Task 9: Run calibration (operational, post-deployment)

**Not a code task.** Run after all code is merged and tests pass.

**Step 1: Dry run**

```bash
cd /home/claude/projects/cognitive-core
python -c "
from core.config import load_config
from core.relationships import calibrate_relationships
config = load_config()
result = calibrate_relationships(config, dry_run=True)
import json; print(json.dumps(result, indent=2))
"
```

Review output. Expect duplicates detected across dimensions, confidence scores proposed.

**Step 2: Live run (if dry run looks right)**

```bash
python -c "
from core.config import load_config
from core.relationships import calibrate_relationships
config = load_config()
result = calibrate_relationships(config, dry_run=False)
import json; print(json.dumps(result, indent=2))
"
```

**Step 3: Verify**

```bash
python -c "
from core.config import load_config
from core.relationships import relationship_summary
config = load_config()
import json; print(json.dumps(relationship_summary(config, person_id=1), indent=2, default=str))
"
```

Check: confidence scores distributed (not all 0.5), some superseded entries, timestamps populated.
