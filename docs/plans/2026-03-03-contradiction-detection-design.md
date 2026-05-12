# Contradiction Detection — Design (Phase 2.2)

## Goal

Detect when observations in the chronicle contradict, supersede, or represent
evolution from existing observations. Surface contradictions for EI resolution.
The EI decides — auto-resolve clear cases, investigate ambiguous ones.

## Architecture

Two-stage pipeline: **candidate selection** (embedding similarity, cheap) then
**classification** (Haiku via pgai in PostgreSQL, accurate).

Two modes of operation:
- **On-demand** — check a specific observation against all active observations
- **Batch scan** — sweep unexamined observation pairs to find contradictions

Core logic in `core/contradictions.py`. Classification via `ai.anthropic_generate`
(pgai extension) called from Python through psycopg2. Two new MCP tools in `server.py`.

### Detection Flow

1. **Embed observations** — Voyage-3 embeddings for observation bodies, stored in
   `identity.observation_embeddings`. Same model as segment embeddings.
2. **Find candidates** — For a given observation, query active observations with
   embedding cosine similarity > 0.7 for the same person. Only active observations.
3. **Classify pairs** — Call Haiku via `ai.anthropic_generate` with structured prompt.
   Returns: relationship type, confidence, reasoning.
4. **Store results** — Save to `memory.contradictions` table.
5. **Auto-resolve clear cases** — `superseding` (high confidence): mark old observation
   superseded. `supporting`/`neutral`: auto-dismiss. `evolving`/`contradicting`: flag
   for EI review at session start.

### Canonical Pair Ordering

To avoid duplicate pairs: always store `observation_a < observation_b` (lower ID first).
Before classifying a pair, check if it already exists. The prompt identifies which
observation is newer using timestamps, not positional ordering.

## Database Schema

### Table: `identity.observation_embeddings`

```sql
CREATE TABLE IF NOT EXISTS identity.observation_embeddings (
    id SERIAL PRIMARY KEY,
    observation_id INT UNIQUE NOT NULL
        REFERENCES identity.observations(id) ON DELETE CASCADE,
    embedding vector(1024),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_obs_embed_observation ON identity.observation_embeddings (observation_id);
```

### Table: `memory.contradictions`

```sql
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

## Classification Prompt

Sent to Haiku via pgai `ai.anthropic_generate`:

```
You are analysing two observations about the same person from a memory system.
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
{"relationship": "...", "confidence": 0.0-1.0, "reasoning": "one sentence"}
```

## Core Functions (`core/contradictions.py`)

### Pure/utility functions
- `embed_observation(config, observation_id)` — embed and store a single observation
- `batch_embed_observations(config, limit=100)` — embed unembedded observations

### Detection functions
- `find_candidates(config, observation_id, threshold=0.7)` — embedding similarity search
- `classify_pair(config, obs_a_id, obs_b_id)` — Haiku classification via pgai
- `detect_for_observation(config, observation_id)` — full pipeline for one observation
- `batch_detect(config, limit=50)` — find and classify unexamined pairs

### Resolution functions
- `auto_resolve(config)` — resolve clear cases (supporting→dismissed, superseding→resolved)
- `get_unresolved(config, limit=20)` — fetch contradictions needing EI review
- `resolve_contradiction(config, contradiction_id, resolution)` — record EI decision

## MCP Tools

### `detect_contradictions`
```python
def detect_contradictions(
    observation_id: int = 0,
    batch: bool = False,
    limit: int = 50,
) -> dict:
```
Run detection for one observation or batch. Returns detected pairs with classifications.

### `contradiction_overview`
```python
def contradiction_overview(
    status: str = "unresolved",
    limit: int = 20,
) -> dict:
```
View contradictions by status. Used at session start to surface issues for review.

## Resolution Logic (EI-driven)

| Classification | Auto-action | EI review needed? |
|---|---|---|
| supporting | Dismiss (not a contradiction) | No |
| neutral | Dismiss (false positive) | No |
| superseding (confidence > 0.8) | Mark old observation superseded | No |
| superseding (confidence <= 0.8) | Flag | Yes — verify before superseding |
| evolving | Flag with temporal context | Yes — add context about what changed |
| contradicting | Flag | Yes — investigate and decide |

## Integration with Session Start

Add unresolved contradictions to `session_start` output so the EI sees them
at the beginning of each session. This is how contradictions get reviewed
naturally, not through a separate workflow.

## Config Additions

```yaml
contradictions:
  similarity_threshold: 0.7
  classification_model: claude-haiku-4-5-20251001
  auto_resolve_confidence: 0.8
  max_batch_size: 50
```

## pgai Setup

The `ai` extension is installed. API key configured via session parameter:
```sql
SET ai.anthropic_api_key = '<key>';
```

For production (triggers, scheduled jobs), set in `postgresql.conf` or via
`ALTER SYSTEM SET ai.anthropic_api_key = '<key>';` so it persists across
sessions. For now, Python code sets it per-connection.

## Dependencies

- pgai extension (`ai`) — already installed in claude DB
- pgvector (`vector`) — already installed, used for observation embeddings
- Voyage-3 API — already configured in config.yaml for query embeddings
- Anthropic API key — already in .env

## Future: Trigger-Based Detection

When journaling produces individual observations (not batch ingestion), a
PostgreSQL trigger on `identity.observations` INSERT could auto-run detection.
Deferred until real-time observation flow exists. For now, batch + on-demand.
