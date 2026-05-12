# Privacy Tiers — Design (Phase 2.3)

## Goal

Classify all chronicle data into privacy tiers and enforce tier-based filtering
on every retrieval path. Prevents sensitive or sovereign data from surfacing in
casual queries. Active enforcement from day one, not just labelling.

## Architecture

Column-per-table approach: `privacy_tier` INT column on segments, observations,
relationships, and journal. Integer-ordered for comparison (`WHERE privacy_tier <= $max_tier`).
Hybrid classification: heuristic rules for obvious cases, Haiku via pgai for the rest.

## Privacy Tiers

| Tier | Value | Meaning | Examples |
|---|---|---|---|
| public | 0 | Safe for external sharing, other EIs, commons | Technical preferences, project names, public opinions |
| personal | 1 | About the person but not sensitive | Coffee preferences, work habits, communication style |
| sensitive | 2 | Could cause harm if exposed | Health details, relationship tensions, financial info, emotional vulnerabilities |
| sovereign | 3 | System internals, credentials, weaponisable | API keys, passwords, security architecture, infrastructure details |

Default tier for unclassified data: `personal` (1) — safe middle ground.

## Database Schema

### Migration: `migrations/003_privacy_tiers.sql`

```sql
ALTER TABLE memory.segments ADD COLUMN privacy_tier INT NOT NULL DEFAULT 1;
ALTER TABLE identity.observations ADD COLUMN privacy_tier INT NOT NULL DEFAULT 1;
ALTER TABLE identity.relationships ADD COLUMN privacy_tier INT NOT NULL DEFAULT 1;
ALTER TABLE memory.journal ADD COLUMN privacy_tier INT NOT NULL DEFAULT 1;

CREATE INDEX idx_segments_privacy ON memory.segments (privacy_tier);
CREATE INDEX idx_observations_privacy ON identity.observations (privacy_tier);
CREATE INDEX idx_relationships_privacy ON identity.relationships (privacy_tier);
CREATE INDEX idx_journal_privacy ON memory.journal (privacy_tier);
```

## Classification

### Heuristic Rules (fast, deterministic, no API cost)

| Pattern | Tier | Rationale |
|---|---|---|
| Contains API keys, tokens, passwords, SSH keys | sovereign (3) | Credentials are always sovereign |
| Contains IP addresses, server paths, infrastructure details | sovereign (3) | System internals |
| Contains medical/health terms in personal context | sensitive (2) | Health information |
| Contains financial specifics (account numbers, salaries) | sensitive (2) | Financial exposure |
| Contains emotional vulnerability, relationship conflict | sensitive (2) | Emotional harm potential |
| Observation domain = 'technical_preference' or 'communication_style' | personal (1) | Default personal knowledge |
| Observation type = 'project_role' with public project | public (0) | Publicly visible role |

### Haiku Classification (via pgai)

For anything not caught by heuristics:

```
You are classifying the privacy sensitivity of a memory observation/segment.

Content: "{body}"
Context: {entity_type}, domain: {domain}, type: {obs_type}

Classify as exactly one of:
- public (0): Safe to share externally. Technical preferences, public project details, general opinions.
- personal (1): About the person but not harmful if exposed. Habits, preferences, working style.
- sensitive (2): Could cause harm. Health, finances, emotional vulnerability, relationship conflicts.
- sovereign (3): Credentials, security architecture, infrastructure details, weaponisable knowledge.

Respond with ONLY this JSON (no markdown, no explanation outside the JSON):
{"privacy_tier": 0-3, "reasoning": "one sentence"}
```

### Classification Timing

- **Backfill**: batch-classify all existing data (heuristics first, Haiku for remainder)
- **Ongoing**: classify at journal write-time and observation extraction time
- **Reclassification**: MCP tool for EI override when automated classification is wrong

## Enforcement

### Retrieval Defaults

| Function | Default max_tier | Rationale |
|---|---|---|
| memory_search() | 1 (personal) | Casual search shouldn't surface sensitive data |
| identity_recall() | 2 (sensitive) | Explicit identity queries can see more |
| memory_context() | 1 (personal) | Briefings stay safe by default |
| session_start() | 1 (personal) | Session context is casual |

All functions accept explicit `max_tier` parameter for override. The EI can
request `max_tier=3` (sovereign) when needed — conscious choice, never default.

### Query Filtering

Added to existing WHERE clauses:

```sql
AND s.privacy_tier <= %(max_tier)s    -- segments
AND o.privacy_tier <= %(max_tier)s    -- observations
AND r.privacy_tier <= %(max_tier)s    -- relationships
```

### Evidence Chain Handling

Evidence links (observation_evidence, relationship_evidence) are unaffected by
privacy tiers. A personal observation can reference a sovereign segment. The
observation surfaces at personal tier; the source segment stays hidden. This is
correct: derived knowledge can be less sensitive than source material.

## Core Functions (`core/privacy.py`)

### Classification
- `classify_entity(config, entity_type, entity_id)` — heuristic first, Haiku fallback
- `batch_classify(config, entity_type, limit=100)` — classify unclassified entities
- `reclassify_entity(config, entity_type, entity_id, tier, reason)` — EI override

### Internal
- `_heuristic_classify(text, entity_type, domain, obs_type)` — pattern matching, returns tier or None
- `_haiku_classify(config, text, entity_type, domain, obs_type)` — pgai classification

## MCP Tools

### `classify_privacy`
```python
def classify_privacy(
    entity_type: str = "",     # segment, observation, relationship, journal
    entity_id: int = 0,        # specific entity, or 0 for batch
    batch: bool = False,
    limit: int = 100,
) -> dict
```

### `privacy_overview`
```python
def privacy_overview() -> dict
```

Returns classification stats per entity type and tier, plus unclassified counts.

## Config Additions

```yaml
privacy:
  default_tier: 1
  classification_model: claude-haiku-4-5-20251001
  search_max_tier: 1
  recall_max_tier: 2
  context_max_tier: 1
  session_max_tier: 1
```

## Backfill Strategy

1. Run migration (everything defaults to personal)
2. Batch-classify all 866 observations (heuristic + Haiku)
3. Batch-classify all 651 segments (heuristic + Haiku)
4. Classify relationships and journal entries
5. Run privacy_overview to verify distribution

## Future: Inference-Side Privacy (Phase 3-4)

PrivacyXray (arxiv 2506.19563) addresses the complementary problem: detecting
when LLMs leak memorized private data during inference. Our privacy tiers
classify data at rest (storage-side). PrivacyXray monitors outputs (inference-side).
When Aegis uses frontier models, this approach could guard against sovereign-tier
chronicle data leaking into model responses. Flagged for Phase 3-4 design.

## Future: TinyBERT Privacy Classifier (Phase 3)

The Haiku-classified chronicle becomes training data for a local privacy
classifier. Privacy BERT-LSTM architecture (BERT embeddings + LSTM for sequence
+ attention mechanism) is worth studying. Interface stays model-agnostic —
swappable from Haiku to local BERT.

## Dependencies

- pgai extension (ai) — installed in claude DB
- pgvector (vector) — installed, used for embeddings
- Anthropic API key — in .env
