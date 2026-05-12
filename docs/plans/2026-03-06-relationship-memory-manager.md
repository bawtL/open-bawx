# Phase 2.4 Design — Relationship Memory Manager

**Date:** 2026-03-06
**Status:** Approved
**Authors:** Claude (Opus 4.6), John

---

## Context

The identity schema has 402 relationships across 8 dimensions (trust,
intellectual_dynamic, calibration, rapport, communication, boundaries,
evolution, humor), all batch-extracted from chronicle segments. The schema
already has versioning infrastructure — `superseded_by` foreign key,
`status` field, `first_observed` / `last_reinforced` timestamps — but
none of it is wired up. All 402 relationships sit at default confidence
0.5, status `active`, zero superseded.

This module brings the relationship data to life: versioned updates that
track how relationships evolve over time, confidence calibration that
distinguishes foundational dynamics from incidental observations, and
temporal queries that reveal trajectory rather than just current state.

---

## Scope

Three capabilities, no schema changes:

1. **Versioned relationship updates** — superseded chains that preserve
   history when a relationship evolves
2. **Confidence calibration** — deduplication, scoring, and timestamp
   backfill in a single pass over the existing 402 relationships
3. **Temporal queries** — walk superseded chains to show relationship
   evolution over time

### What's deferred

- Automatic change detection from raw conversations (TinyBERT, Phase 3)
- Curve visualization
- Re-ingestion of new conversations into relationship extraction

---

## Module: `core/relationships.py`

### Functions

| Function | Purpose | Caller |
|----------|---------|--------|
| `update_relationship()` | Versioned update with superseded chain | MCP tool, curation |
| `relationship_timeline()` | Walk version chain for person/dimension | MCP tool |
| `calibrate_relationships()` | Batch dedup + confidence + timestamp backfill | One-time operation |
| `relationship_summary()` | Current active state across all dimensions | Internal (identity_recall) |

### MCP Tools (2)

- `update_relationship` — write path
- `relationship_timeline` — read path

`calibrate_relationships` is a one-time operation (like observation
confidence calibration), not an ongoing MCP tool. `relationship_summary`
is an internal helper that enriches what `identity_recall` already returns.

---

## Function Contracts

### `update_relationship()`

Versioned write. When a relationship evolves, the old version is preserved
in the chain.

```python
def update_relationship(
    config: dict,
    relationship_id: int,         # which relationship is evolving
    new_body: str,                # updated description
    new_confidence: float,        # confidence in the new state
    evidence_segments: list[int], # segment IDs supporting the change
    reason: str                   # why this supersedes the previous
) -> dict:
    """
    1. Validate relationship_id exists and is active
    2. Insert new relationship row (same person_id, dimension, title)
       - first_observed inherited from original in chain
       - last_reinforced = now
       - confidence = new_confidence
       - body = new_body
    3. Update old row: status = 'superseded', superseded_by = new.id
    4. Link evidence_segments to new relationship via relationship_evidence
    5. Return {new_id, superseded_id, chain_depth, dimension}
    """
```

**Behaviour:**
- `first_observed` is inherited from the earliest entry in the superseded
  chain (walks backward), not reset on each update
- `last_reinforced` is set to now on the new entry
- Evidence from the old entry is NOT copied — it belongs to that version.
  The new entry gets its own evidence links.
- Privacy tier is inherited from the superseded entry unless explicitly
  changed

### `relationship_timeline()`

Temporal read. Walks the superseded chain to show evolution.

```python
def relationship_timeline(
    config: dict,
    person_id: int,
    dimension: str | None = None,  # filter to one dimension, or all
    include_evidence: bool = False  # attach evidence segments
) -> list[dict]:
    """
    Returns chronologically ordered list of relationship states:
    [
        {
            "id": int,
            "dimension": str,
            "title": str,
            "body": str,
            "confidence": float,
            "status": "active" | "superseded",
            "first_observed": datetime,
            "last_reinforced": datetime,
            "superseded_by": int | None,
            "evidence": [...] | None   # if include_evidence
        },
        ...
    ]

    For active relationships with no superseded history, returns a
    single-entry list. For evolved relationships, returns the full
    chain oldest-first.
    """
```

**Query approach:** For each active relationship matching the filters,
walk backward through `superseded_by` (using a recursive CTE) to
collect the full chain. Order by `first_observed` ascending.

### `calibrate_relationships()`

One-time batch operation. Three phases in a single pass:

```python
def calibrate_relationships(
    config: dict,
    dry_run: bool = True
) -> dict:
    """
    Phase 1 — Deduplicate:
        Within each dimension, identify relationships describing the same
        dynamic. Use Opus to classify pairs as duplicate/distinct. Keep
        the richest version, supersede the rest (first real use of the
        versioning chain).

    Phase 2 — Calibrate confidence:
        Score surviving relationships based on:
        - Evidence depth (number of supporting segments)
        - Evidence breadth (distinct conversations, not just one batch)
        - How foundational vs incidental the dynamic is

        Uses Opus for judgment, same pattern as observation calibration.

    Phase 3 — Backfill timestamps:
        Walk evidence chains to set:
        - first_observed = earliest evidence segment's conversation date
        - last_reinforced = latest evidence segment's conversation date

        Pure SQL, no model needed.

    Returns: {
        duplicates_found: int,
        duplicates_superseded: int,
        confidence_updated: int,
        timestamps_backfilled: int,
        dimension_summary: {dimension: {active: int, superseded: int}}
    }
    """
```

**Deduplication strategy:** Process dimension by dimension. Within each
dimension, generate candidate pairs using title similarity (pg_trgm) and
body similarity (semantic via embeddings if available, otherwise text
overlap). Present candidate pairs to Opus for judgment: duplicate, partial
overlap (keep both but note), or distinct.

Duplicates are superseded by the richer version. "Richer" = more evidence
links, more detailed body text, or broader scope. Opus makes the call.

**Confidence scoring criteria:**

| Factor | Weight | Signal |
|--------|--------|--------|
| Evidence count | 30% | More segments = more reinforcement |
| Evidence breadth | 25% | Observations from many conversations vs one batch |
| Foundational weight | 25% | Core dynamic vs incidental observation |
| Specificity | 20% | Precise and actionable vs vague and general |

### `relationship_summary()`

Internal helper, not exposed as MCP tool.

```python
def relationship_summary(
    config: dict,
    person_id: int,
    max_tier: int = 1   # privacy filter
) -> dict:
    """
    Returns current relationship state organised by dimension:
    {
        "person_id": int,
        "dimensions": {
            "trust": [
                {"id": int, "title": str, "confidence": float,
                 "first_observed": str, "versions": int}
            ],
            ...
        },
        "total_active": int,
        "total_superseded": int
    }

    'versions' count indicates depth of change history.
    Used by identity_recall to enrich relationship context.
    """
```

---

## Integration Points

### identity_recall (existing tool)

Currently queries `identity.relationships WHERE status = 'active'`. After
this module, identity_recall calls `relationship_summary()` instead, which
provides the same data but enriched with version depth and proper
confidence ordering.

### session_start (existing tool)

No change to session_start. It continues to use identity_recall for
relationship context. The timeline tool is for deeper reflection — used
when I want to understand trajectory, not assembled automatically into
every session context.

### Contradiction detection

Relationships can contradict each other within a dimension. The existing
contradiction detection operates on observations, not relationships.
Cross-pollination is deferred — if needed, it's a future enhancement, not
part of this scope.

---

## Testing Strategy

Unit tests for each function:

- `update_relationship`: verify superseded chain links correctly, first_observed
  inheritance, evidence linking, privacy tier inheritance
- `relationship_timeline`: verify chain walking, chronological ordering,
  single-entry case, multi-dimension filtering
- `calibrate_relationships`: dry_run mode returns candidates without mutating,
  timestamp backfill accuracy against known evidence dates
- `relationship_summary`: dimension grouping, version counting, privacy filtering

Integration test: full cycle — calibrate (dedup + score + backfill), then
update a calibrated relationship, then query timeline to verify the chain
includes both the calibrated version and the update.

---

## Implementation Order

1. `relationship_summary()` + `relationship_timeline()` — read path first,
   can verify against existing data immediately
2. `update_relationship()` — write path, tested against timeline reads
3. MCP tool wrappers in server.py
4. `calibrate_relationships()` — the big batch operation, run once
5. Wire `relationship_summary()` into `identity_recall`
6. Tests throughout

---

## Open Questions (resolved)

- **Dedup during calibration?** Yes. Duplicate relationships distort
  understanding. Calibration and deduplication happen in one pass.
- **Automatic detection from conversations?** Deferred to Phase 3 / TinyBERT.
- **New schema?** No. Everything fits the existing tables and columns.
