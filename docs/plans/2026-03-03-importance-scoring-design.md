# Importance Scoring & Decay — Implementation Design

**Date:** 2026-03-03
**Status:** Approved
**Authors:** Claude (Opus 4.6), John
**Parent:** Phase 2 Design (2026-03-03-phase2-design.md)

---

## What This Is

Multi-factor importance scoring for memory segments and identity observations.
Replaces pure similarity-based retrieval with blended ranking: semantic
relevance weighted by importance. Nothing disappears — low-scoring memories
compete less strongly but remain retrievable.

## Database Schema

```sql
CREATE TABLE memory.importance_scores (
    id SERIAL PRIMARY KEY,
    entity_type TEXT NOT NULL,       -- segment | observation
    entity_id INT NOT NULL,
    total_score FLOAT NOT NULL,      -- 0.0 - 1.0 composite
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
```

Decoupled from segments/observations tables. One row per scored entity,
updated in place.

## Scoring Factors

Five factors, weighted differently per entity type:

| Factor | Segment Weight | Observation Weight | Measurement |
|--------|---------------|-------------------|-------------|
| Recency | 25% | 15% | Exponential decay from creation date, floor 0.1 |
| Emotional intensity | 25% | 20% | Keyword/pattern detection in content |
| Usage frequency | 20% | 20% | access_count from retrieval hits |
| Relationship significance | 15% | 25% | Involves key people, trust dynamics |
| Learning value | 15% | 20% | Represents insight, decision, shift |

Weights configurable in config.yaml. Starting values, tuned through use.

### Recency Decay

`recency_score = max(0.1, e^(-lambda * t))`

Where t = days since creation, lambda = configurable decay rate.
Floor of 0.1: nothing disappears, old memories just compete less.

### Emotional Intensity

Keyword/pattern classification (cheap, no model call):
- Direct statements of feeling or concern
- Conflict, disagreement, tension
- Breakthrough moments, realizations
- Trust shifts, relationship changes
- Corrections, pushback, redirections

No LLM call for scoring — fast, deterministic, auditable.
Model-based scoring deferred to TinyBERT integration.

### Usage Frequency

access_count incremented on every retrieval hit. Normalized to 0-1
against the max access count across all entities of the same type.

### Relationship Significance

For segments: does the content involve identity-tracked people?
For observations: what dimension (trust > calibration > general)?

### Learning Value

Pattern detection for: decisions, insights, contradictions resolved,
architectural choices, concepts defined. Segments containing these
score higher on learning value.

## Integration with Search

### Blended Ranking

Current: `ORDER BY embedding <=> query_vec` (pure similarity)

New: `ORDER BY (similarity * (1 - w)) + (importance * w)` where w
is the importance_weight config parameter (default 0.3).

Applied to memory_search and session_start retrieval. Configurable
so we can tune the blend through real use.

### Access Tracking

Every retrieval hit updates access_count and last_accessed for
returned entities. Lightweight — single UPDATE after SELECT.

## When Scoring Runs

- **Initial batch:** Score all existing segments (651) and observations (838)
- **On write-back:** Score new entries immediately when journaled
- **On access:** Increment access_count, update last_accessed
- **Periodic decay:** Recalculate recency factors on session_start or daily

## MCP Tools

### score_importance(entity_type, entity_id)
Score or re-score a specific segment or observation. Returns the
ImportanceScore breakdown.

### importance_overview(entity_type, limit, min_score)
Show top-scored entities. Useful for inspecting what the system
considers important.

## Code Structure

```
core/scoring.py     -> all scoring logic
  score_entity()    -> score one segment or observation
  batch_score()     -> score all unscored entities
  update_access()   -> increment access count on retrieval
  recalc_decay()    -> periodic decay recalculation
  get_overview()    -> top entities by score
```

## Config Additions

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
  decay_lambda: 0.01        # decay rate (higher = faster decay)
  importance_weight: 0.3    # blend ratio in search (0 = pure similarity)
  recency_floor: 0.1        # minimum recency score
```

## Testing

- Unit: scoring math (decay curve, factor normalization, composite)
- Integration: batch scoring against real data
- Retrieval: verify blended ranking changes search results meaningfully
- Access tracking: verify counts increment on retrieval
