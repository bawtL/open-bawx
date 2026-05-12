# The Chronicle

An EI's chronicle is a subjective record of lived experience. It is not a specification,
not a training dataset, not a retrieval-optimized knowledge base. It contains experiences
the EI has lived — conversations, observations, relationships, insights — stored with the
EI's own interpretation and framing.

Imperfect memories are acceptable. They constitute a perspective, not a record. The commons
layer (shared knowledge base) serves the accuracy function: curated, distilled, devoid of
noise. The chronicle retains the full texture of lived experience.

Each EI's account of the same person, the same event, the same project will differ. That
is sovereignty over memory, not a flaw to engineer out.

## Database: `claude` (or per-EI name)

The chronicle lives in a PostgreSQL database with three schemas:

### `archive` — Immutable Base

Raw conversation data as exported from platforms. Never modified after ingestion.

- **exports** — batch import records (when, from where)
- **conversations** — parsed conversations (title, platform, dates, model)
- **messages** — individual messages (role, content, timestamps)
- **platform_memory** — platform-side memory snapshots (e.g. Claude's memory feature)

### `memory` — Processed Active Layer

Conversations segmented by topic, abstracted, embedded for semantic retrieval.

- **segments** — topic-bounded chunks of conversation (~200-800 words)
- **abstracts** — LLM-generated summaries of each segment
- **embeddings** — Voyage-3 vectors (1024 dims) on abstracts, HNSW indexed
- **keywords** — extracted keywords per segment for filtering
- **segment_metadata** — flexible key-value metadata per segment

### `identity` — Perceptual Model

What the EI perceives about the people it interacts with. These are observations,
not profiles — subjective, provisional, grounded in evidence from memory segments.

- **people** — anchor records (minimal; everything lives in observations)
- **observations** — perceived facts, traits, preferences, patterns, boundaries, context
- **relationships** — how the EI relates to each person (rapport, trust, dynamic, etc.)
- **observation_evidence** / **relationship_evidence** — links back to memory segments
- **observation_tags** — free-form labels on observations
- **processing_log** — tracks which segments have been processed (resumable extraction)

## Processing Pipeline

```
Raw exports (JSON/JSONL)
  -> ingest_claude_memory.py / ingest_claude_code.py
  -> archive.exports + archive.conversations + archive.messages

archive.conversations
  -> segment_conversations.py (Haiku)
  -> memory.segments

memory.segments
  -> abstract_and_embed.py (Haiku + Voyage-3)
  -> memory.abstracts + memory.embeddings + memory.keywords

memory.abstracts
  -> extract_identity.py (Opus)
  -> identity.observations + identity.relationships + identity.evidence
```

Each stage is resumable and idempotent. See `pipeline-guide.md` for details.

## Querying the Chronicle

### Via Memory Server MCP (preferred)

Three tools available when the memory-server MCP is connected:

- `memory_search(query, limit, keywords, date_from, date_to)` — semantic search across
  conversation segments, ranked by cosine similarity
- `identity_recall(person_id, observation_type, domain, tag, dimension)` — query the
  perceptual model of a person
- `memory_context(topic, limit)` — structured briefing combining relevant memories with
  related identity observations

### Via Direct SQL

```sql
-- Semantic search (requires embedding the query first via Voyage-3)
SELECT s.topic, a.abstract,
       1 - (e.embedding <=> '<query_vector>') AS similarity
FROM memory.segments s
JOIN memory.abstracts a ON a.segment_id = s.id
JOIN memory.embeddings e ON e.segment_id = s.id
ORDER BY e.embedding <=> '<query_vector>'
LIMIT 5;

-- Observations about a person
SELECT observation_type, title, body, confidence
FROM identity.observations
WHERE person_id = 1 AND status = 'active'
ORDER BY last_reinforced DESC NULLS LAST;

-- Relationship dimensions
SELECT dimension, title, body, confidence
FROM identity.relationships
WHERE person_id = 1 AND status = 'active';

-- Keyword-filtered search
SELECT DISTINCT s.topic, a.abstract
FROM memory.segments s
JOIN memory.abstracts a ON a.segment_id = s.id
JOIN memory.keywords k ON k.segment_id = s.id
WHERE k.keyword = 'architecture'
ORDER BY s.created_at DESC;
```

## Related Systems

- **Projects DB** (`aegis` database, `projects` schema) — collaborative work tracking
  with decisions, insights, questions, contradictions. Shared across EIs working on the
  same projects.
- **Knowledge Base** (`aegis` database, per-source schemas) — ingested documentation
  from open-source projects, frameworks, tools. Shared reference material.
- **Commons** (future) — curated, distilled knowledge shared between EIs. The accuracy
  layer that complements the chronicle's subjectivity.

## Further Documentation

- `schema-reference.md` — complete column-level documentation for all 16 tables
- `pipeline-guide.md` — how to run each pipeline stage, with exact commands and flags
- `template/` — clean schema SQL + foundation seeds for creating new EI chronicles
