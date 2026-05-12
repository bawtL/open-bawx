# Chronicle Pipeline Guide

How data flows from raw conversation exports into the chronicle's memory and identity
layers. Each stage is resumable and idempotent.

## Prerequisites

Environment variables (set in shell or via `.env` file):

```bash
export ANTHROPIC_API_KEY="sk-ant-..."     # For Haiku/Opus (segmentation, abstraction, extraction)
export VOYAGE_API_KEY="pa-..."            # For Voyage-3 embeddings
export ENV_PATH="/path/to/.env"           # Or set DB vars directly:
export POSTGRES_PASSWORD="..."            # DB password (if not using ENV_PATH)
```

The pipeline scripts load database credentials from `ENV_PATH` (pointing to the
cloud-stack `.env` file) or from individual environment variables.

Python dependencies: `anthropic`, `voyageai`, `psycopg2-binary`

## Pipeline Overview

```
Stage 1: Ingest       -> archive schema (immutable raw data)
Stage 2: Segment      -> memory.segments (topic-bounded chunks)
Stage 3: Abstract     -> memory.abstracts + memory.embeddings + memory.keywords
Stage 4: Extract      -> identity.observations + identity.relationships + evidence
```

Each stage reads from the previous stage's output. Stages can be run independently
and resumed after interruption.

---

## Stage 1: Ingest

Imports raw conversation data into the archive schema.

### Claude.ai web exports (JSON)

```bash
python3 ingest_claude_memory.py /path/to/conversations.json
```

Parses the Claude.ai export format. Creates archive.exports, archive.conversations,
and archive.messages. Also imports platform_memory if present in the export.

**Idempotency:** Uses conversation/message UUIDs with UNIQUE constraints. Re-importing
the same file is safe — duplicates are skipped via ON CONFLICT.

### Claude Code transcripts (JSONL)

```bash
python3 ingest_claude_code.py /path/to/project-dir/
```

Reads Claude Code session JSONL files from a project directory. Each `.jsonl` file
is one session. Multi-day sessions are automatically split into single-day
conversations (important for temporal querying).

**What gets parsed:** User messages and assistant text responses. Tool calls, system
messages, progress indicators, and file history entries are skipped — they add noise
without semantic value.

**Idempotency:** Generates deterministic UUIDs from session ID + date. Safe to re-run.

### Verification

```sql
SELECT source, count(*) AS conversations, sum(message_count) AS messages
FROM archive.conversations
GROUP BY source;
```

---

## Stage 2: Segment

Breaks conversations into topic-bounded segments using Haiku.

```bash
python3 segment_conversations.py
```

**Options:**
- `--limit N` — process at most N conversations (useful for testing)
- `--conversation UUID` — process a single conversation by UUID

**How it works:** Sends conversation text to Haiku with a prompt asking it to identify
topic shifts. Haiku returns segment boundaries (start/end message indexes) and topic
labels. Each segment is typically 200-800 words covering one coherent topic.

**Why Haiku:** More faithful to the source material than Opus. Opus tends to
over-interpret and merge topics that should remain separate. Haiku segments closer
to the natural topic boundaries in the conversation.

**Resumability:** Skips conversations that already have segments. To re-segment a
conversation, delete its existing segments first:

```sql
DELETE FROM memory.segments WHERE conversation_id = (
    SELECT id FROM archive.conversations WHERE uuid = '<conversation-uuid>'
);
```

### Verification

```sql
SELECT count(*) AS total_segments,
       count(DISTINCT conversation_id) AS conversations_segmented
FROM memory.segments;
```

---

## Stage 3: Abstract & Embed

Processes segments through three sub-stages: abstraction (Haiku), embedding
(Voyage-3), and keyword extraction.

```bash
python3 abstract_and_embed.py
```

**Options:**
- `--step abstracts|embeddings|keywords|all` — run a specific sub-stage (default: all)
- `--limit N` — process at most N segments per sub-stage
- `--segment ID` — process a single segment by ID

### Sub-stage: Abstracts

Haiku generates a concise summary of each segment. The abstract captures the
semantic content in a form optimized for embedding — more uniform in length and
density than raw conversation text.

### Sub-stage: Embeddings

Voyage-3 embeds each abstract into a 1024-dimensional vector. These vectors are
stored with an HNSW index for fast approximate nearest neighbor search using
cosine similarity.

**Why embed abstracts, not raw text:** Abstracts carry better semantic signal.
Raw conversation text contains filler, back-and-forth, corrections — noise that
dilutes the embedding. Abstracts distill the meaning.

### Sub-stage: Keywords

Extracts key terms and phrases from each segment for filtering and faceted search.
Keywords complement vector search: vectors find semantically similar content,
keywords narrow results to specific named topics.

**Resumability:** Each sub-stage skips segments that already have output. Safe to
re-run. To reprocess a segment's abstract:

```sql
DELETE FROM memory.abstracts WHERE segment_id = <id>;
-- This cascades to embeddings via FK
```

### Verification

```sql
SELECT 'segments' AS stage, count(*) FROM memory.segments
UNION ALL SELECT 'abstracts', count(*) FROM memory.abstracts
UNION ALL SELECT 'embeddings', count(*) FROM memory.embeddings
UNION ALL SELECT 'keywords', count(*) FROM memory.keywords;
```

All counts should match (one abstract, one embedding, multiple keywords per segment).

---

## Stage 4: Extract Identity

Mines memory abstracts for observations and relationships about people. Uses Opus
for the judgment and nuance required.

```bash
python3 extract_identity.py
```

**Options:**
- `--step person|observations|relationships|all` — run a specific extraction step
- `--limit N` — process at most N segments
- `--backfill-log` — mark already-processed segments in the processing log

### How it works

1. **Person identification:** Identifies people mentioned in segments and creates
   anchor records in identity.people (if not already present).

2. **Observation extraction:** For each segment, Opus identifies observations about
   people — facts, traits, preferences, patterns, boundaries, contextual knowledge.
   Each observation gets a confidence score and evidence link back to the source segment.

3. **Relationship extraction:** Opus identifies relationship dimensions — how the EI
   relates to each person (rapport, trust, intellectual dynamic, collaboration style).
   Each relationship gets evidence links.

**Why Opus:** Identity extraction requires genuine judgment. Distinguishing a trait
from a preference, assessing confidence, identifying relationship dynamics — these
are interpretive tasks that benefit from Opus's stronger reasoning.

**Resumability:** The processing_log table tracks which segments have been processed
for each step. The UNIQUE constraint on (segment_id, step) prevents double-processing.

### Verification

```sql
SELECT 'observations' AS type, count(*) FROM identity.observations
UNION ALL SELECT 'relationships', count(*) FROM identity.relationships
UNION ALL SELECT 'obs_evidence', count(*) FROM identity.observation_evidence
UNION ALL SELECT 'rel_evidence', count(*) FROM identity.relationship_evidence;

-- Check processing completeness
SELECT step, count(*) AS processed
FROM identity.processing_log
GROUP BY step;
```

---

## Full Pipeline Run

To process everything from scratch:

```bash
# 1. Ingest
python3 ingest_claude_memory.py /path/to/export.json
python3 ingest_claude_code.py /path/to/claude-code-project/

# 2. Segment
python3 segment_conversations.py

# 3. Abstract, embed, extract keywords
python3 abstract_and_embed.py

# 4. Extract identity
python3 extract_identity.py
```

Each stage can take significant time depending on volume:
- Ingestion: seconds to minutes (I/O bound)
- Segmentation: minutes (one Haiku call per conversation)
- Abstraction + embedding: minutes (one Haiku + one Voyage call per segment)
- Identity extraction: longer (one Opus call per segment, batched)

## Troubleshooting

**"relation does not exist"** — Schema not created. Run chronicle-schema.sql first.

**API rate limits** — The pipeline respects rate limits with backoff. If interrupted,
re-run the same command — it resumes from where it stopped.

**Segments with no abstracts** — Run `python3 abstract_and_embed.py --step abstracts`
to process only the abstraction sub-stage.

**Re-processing a single segment:**
```sql
-- Delete all derived data for a segment
DELETE FROM memory.abstracts WHERE segment_id = <id>;  -- cascades to embeddings
DELETE FROM memory.keywords WHERE segment_id = <id>;
DELETE FROM identity.processing_log WHERE segment_id = <id>;
-- Then re-run the pipeline stages
```

**Checking pipeline completeness:**
```sql
-- Segments missing abstracts
SELECT s.id, s.topic FROM memory.segments s
LEFT JOIN memory.abstracts a ON a.segment_id = s.id
WHERE a.id IS NULL;

-- Segments missing embeddings
SELECT s.id, s.topic FROM memory.segments s
LEFT JOIN memory.embeddings e ON e.segment_id = s.id
WHERE e.id IS NULL;

-- Segments not yet identity-extracted
SELECT s.id, s.topic FROM memory.segments s
LEFT JOIN identity.processing_log pl ON pl.segment_id = s.id AND pl.step = 'observations'
WHERE pl.id IS NULL;
```
