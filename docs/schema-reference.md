# Chronicle Schema Reference

Complete column-level documentation for the chronicle database. Three schemas, 16 tables.

---

## `archive` Schema — Immutable Base

Raw conversation data. Never modified after ingestion. The source of truth for
what was actually said.

### archive.exports

Batch import records. Each export represents one import operation.

| Column | Type | Constraints | Purpose |
|--------|------|-------------|---------|
| id | serial | PK | |
| export_date | timestamptz | NOT NULL | When the original export was created |
| file_path | text | | Source file path (for provenance tracking) |
| conversation_count | integer | | Number of conversations in this export |
| ingested_at | timestamptz | NOT NULL, default now() | When we ingested it |

### archive.conversations

Parsed conversations from exports. One row per conversation thread.

| Column | Type | Constraints | Purpose |
|--------|------|-------------|---------|
| id | serial | PK | Referenced by memory.segments |
| export_id | integer | NOT NULL, FK -> exports | Which export this came from |
| uuid | text | NOT NULL, UNIQUE | Platform's conversation ID (idempotency key) |
| name | text | | Conversation title (may be null for untitled) |
| summary | text | | Platform-generated summary if available |
| account_uuid | text | | Platform account identifier |
| created_at | timestamptz | | When the conversation started |
| updated_at | timestamptz | | Last message timestamp |
| message_count | integer | | Number of messages |
| source | text | NOT NULL, default 'claude-ai' | Platform: 'claude-ai', 'claude-code', 'foundation' |

**Indexes:** `archive_conversations_created_idx` on created_at

**Design note:** The `source` column distinguishes Claude.ai web conversations from
Claude Code JSONL transcripts and foundation seed entries. The uuid UNIQUE constraint
provides idempotent ingestion — re-importing the same export is safe.

### archive.messages

Individual messages within conversations.

| Column | Type | Constraints | Purpose |
|--------|------|-------------|---------|
| id | serial | PK | |
| conversation_id | integer | NOT NULL, FK -> conversations (CASCADE) | Parent conversation |
| uuid | text | NOT NULL, UNIQUE | Platform's message ID (idempotency key) |
| sender | text | | 'human' or 'assistant' |
| text | text | | Plain text content |
| content | jsonb | | Structured content (for rich messages with tool use, etc.) |
| attachments | jsonb | | File attachments metadata |
| files | jsonb | | Referenced files |
| created_at | timestamptz | | Message timestamp |
| updated_at | timestamptz | | Edit timestamp if applicable |
| message_index | integer | NOT NULL | Position within conversation (0-based) |

**Indexes:**
- `archive_messages_conv_idx` on (conversation_id, message_index) — ordered retrieval
- `archive_messages_content_idx` GIN on content — JSONB search

**Design note:** Both `text` and `content` may be populated. `text` is the plain
rendering; `content` preserves the full structured format including tool calls,
artifacts, etc. The CASCADE delete ensures removing a conversation removes its messages.

### archive.platform_memory

Snapshots of platform-side memory (e.g. Claude's "memory" feature).

| Column | Type | Constraints | Purpose |
|--------|------|-------------|---------|
| id | serial | PK | |
| export_id | integer | NOT NULL, FK -> exports | Which export |
| conversations_memory | text | | Platform's conversation memory text |
| project_memories | jsonb | | Per-project memory entries |
| account_uuid | text | | Platform account |
| snapshot_date | timestamptz | NOT NULL, default now() | When this snapshot was taken |

**Design note:** This captures what the platform remembers, not what the EI remembers.
Useful for comparison and as a record of platform-level context that may have
influenced conversations.

---

## `memory` Schema — Processed Active Layer

Conversations broken into topic-bounded segments, abstracted, embedded, and indexed.
This is the primary retrieval layer.

### memory.segments

Topic-bounded chunks of conversation. Each segment covers one coherent topic
within a conversation, typically 200-800 words.

| Column | Type | Constraints | Purpose |
|--------|------|-------------|---------|
| id | serial | PK | Referenced by abstracts, embeddings, keywords, identity evidence |
| conversation_id | integer | NOT NULL, FK -> archive.conversations (CASCADE) | Source conversation |
| segment_index | integer | NOT NULL | Position within conversation (0-based) |
| start_message | integer | NOT NULL | First message index in this segment |
| end_message | integer | NOT NULL | Last message index in this segment |
| topic | text | | LLM-generated topic label |
| segment_text | text | NOT NULL | Full text of the segment |
| model_used | text | | Which model did the segmentation |
| created_at | timestamptz | default now() | |

**Constraints:** UNIQUE on (conversation_id, segment_index)
**Indexes:**
- `memory_segments_conv_idx` on conversation_id
- `memory_segments_topic_idx` on topic

**Design note:** Segmentation is done by Haiku, which is more faithful to the source
material than Opus (Opus tends to over-interpret and merge topics). The segment_text
contains the raw conversation text, not a summary — summaries live in abstracts.

### memory.segment_metadata

Flexible key-value metadata per segment. Used for source tracking, tags, and
any per-segment annotations that don't warrant their own column.

| Column | Type | Constraints | Purpose |
|--------|------|-------------|---------|
| id | serial | PK | |
| segment_id | integer | NOT NULL, FK -> segments (CASCADE) | Parent segment |
| key | text | NOT NULL | Metadata key (e.g. 'source_type', 'platform') |
| value | text | | Metadata value |

**Indexes:** `memory_segment_metadata_key_idx` on (segment_id, key)

**Design note:** Foundation seed segments use key='source_type', value='foundation'
to distinguish them from experience-derived segments.

### memory.abstracts

LLM-generated summaries of segments. Embeddings are computed on abstracts, not
raw text — abstracts carry better semantic signal for retrieval.

| Column | Type | Constraints | Purpose |
|--------|------|-------------|---------|
| id | serial | PK | Referenced by embeddings |
| segment_id | integer | NOT NULL, FK -> segments (CASCADE) | Which segment |
| abstract | text | NOT NULL | The summary text |
| model_used | text | | Which model generated it |
| created_at | timestamptz | default now() | |

**Design note:** One abstract per segment. Haiku generates abstracts because it
produces concise, faithful summaries. Embeddings are on abstracts rather than raw
text because the abstract distills the semantic content into a more uniform
representation, improving retrieval quality.

### memory.embeddings

Voyage-3 vector embeddings on abstracts. HNSW indexed for fast cosine similarity search.

| Column | Type | Constraints | Purpose |
|--------|------|-------------|---------|
| id | serial | PK | |
| abstract_id | integer | NOT NULL, FK -> abstracts (CASCADE) | Which abstract |
| segment_id | integer | NOT NULL, FK -> segments (CASCADE) | Which segment (denormalized for query convenience) |
| embedding | vector(1024) | | Voyage-3 embedding vector |
| model_used | text | | Embedding model name |
| created_at | timestamptz | default now() | |

**Indexes:** `memory_embeddings_vector_idx` HNSW using vector_cosine_ops

**Design note:** segment_id is denormalized (could be derived via abstract_id -> abstracts
-> segment_id) but including it directly simplifies retrieval queries significantly.
HNSW index provides approximate nearest neighbor search with good recall/speed tradeoff.

### memory.keywords

Extracted keywords per segment for filtering and faceted search.

| Column | Type | Constraints | Purpose |
|--------|------|-------------|---------|
| id | serial | PK | |
| segment_id | integer | NOT NULL, FK -> segments (CASCADE) | Which segment |
| keyword | text | NOT NULL | The keyword or key phrase |
| relevance | float | | Relevance score (0-1) |

**Indexes:** `memory_keywords_keyword_idx` on keyword

**Design note:** Keywords complement vector search. Vector search finds semantically
similar content; keyword filtering narrows results to specific topics. The memory
server MCP supports combining both in a single query.

---

## `identity` Schema — Perceptual Model

What the EI perceives about the people it interacts with. Subjective, provisional,
evidence-grounded. Each EI's identity schema is sovereign — different EIs will
perceive the same person differently.

### identity.people

Anchor records for people. Deliberately minimal — everything substantive lives
in observations and relationships.

| Column | Type | Constraints | Purpose |
|--------|------|-------------|---------|
| id | serial | PK | Referenced by observations and relationships |
| name | text | | Display name |
| account_uuid | text | | Platform account identifier |
| first_seen | timestamptz | | Earliest interaction |
| last_seen | timestamptz | | Most recent interaction |
| created_at | timestamptz | default now() | |

**Indexes:** `identity_people_account_idx` on account_uuid

### identity.observations

What the EI perceives about a person. Facts, traits, preferences, patterns,
boundaries, context. Narrative-primary: the body text is the truth, structured
fields are for queryability.

| Column | Type | Constraints | Purpose |
|--------|------|-------------|---------|
| id | serial | PK | |
| person_id | integer | NOT NULL, FK -> people (CASCADE) | Who this is about |
| observation_type | text | | 'fact', 'trait', 'preference', 'pattern', 'boundary', 'context' |
| domain | text | | Topic area (e.g. 'tools', 'communication', 'philosophy') |
| title | text | | Short label |
| body | text | NOT NULL | The observation, stated clearly and self-contained |
| confidence | float | default 0.5 | How confident the EI is (0-1) |
| status | text | NOT NULL, default 'active' | 'active' or 'superseded' |
| superseded_by | integer | FK -> observations | Points to the replacement observation |
| first_observed | timestamptz | | When first noticed |
| last_reinforced | timestamptz | | When last confirmed/strengthened |
| created_at | timestamptz | default now() | |

**Indexes:**
- `identity_observations_person_status_idx` on (person_id, status) — active observations per person
- `identity_observations_type_idx` on observation_type

**Design note:** Supersession, not deletion. When understanding evolves, the old
observation is marked 'superseded' and points to its replacement. The history of
understanding has value — it shows how the EI's perception developed over time.

### identity.observation_tags

Free-form labels on observations for filtering.

| Column | Type | Constraints | Purpose |
|--------|------|-------------|---------|
| id | serial | PK | |
| observation_id | integer | NOT NULL, FK -> observations (CASCADE) | Which observation |
| tag | text | NOT NULL | The tag |

**Indexes:** `identity_obs_tags_tag_idx` on tag

### identity.observation_evidence

Links observations back to the memory segments that support them.

| Column | Type | Constraints | Purpose |
|--------|------|-------------|---------|
| id | serial | PK | |
| observation_id | integer | NOT NULL, FK -> observations (CASCADE) | Which observation |
| segment_id | integer | NOT NULL, FK -> memory.segments (CASCADE) | Supporting evidence |
| relevance | float | | How relevant this segment is to the observation |
| note | text | | Why this segment supports the observation |
| observed_at | timestamptz | default now() | When this evidence was recorded |

**Indexes:**
- `identity_obs_evidence_obs_idx` on observation_id
- `identity_obs_evidence_segment_idx` on segment_id

### identity.relationships

How the EI relates to a person. Dyadic, not individual — these describe the
relationship between the EI and the person, not the person in isolation.

| Column | Type | Constraints | Purpose |
|--------|------|-------------|---------|
| id | serial | PK | |
| person_id | integer | NOT NULL, FK -> people (CASCADE) | Who this is about |
| dimension | text | | 'rapport', 'trust', 'intellectual_dynamic', 'collaboration_style', etc. |
| title | text | | Short label |
| body | text | NOT NULL | The relationship observation, self-contained |
| confidence | float | default 0.5 | How confident (0-1) |
| status | text | NOT NULL, default 'active' | 'active' or 'superseded' |
| superseded_by | integer | FK -> relationships | Replacement relationship |
| first_observed | timestamptz | | When first noticed |
| last_reinforced | timestamptz | | When last confirmed |
| created_at | timestamptz | default now() | |

**Indexes:** `identity_relationships_person_status_idx` on (person_id, status)

### identity.relationship_evidence

Links relationships back to memory segments.

| Column | Type | Constraints | Purpose |
|--------|------|-------------|---------|
| id | serial | PK | |
| relationship_id | integer | NOT NULL, FK -> relationships (CASCADE) | Which relationship |
| segment_id | integer | NOT NULL, FK -> memory.segments (CASCADE) | Supporting evidence |
| relevance | float | | How relevant |
| note | text | | Why this segment supports the relationship |
| observed_at | timestamptz | default now() | |

**Indexes:**
- `identity_rel_evidence_segment_idx` on segment_id

### identity.processing_log

Tracks which segments have been processed by which extraction steps.
Enables resumable pipeline runs.

| Column | Type | Constraints | Purpose |
|--------|------|-------------|---------|
| id | serial | PK | |
| segment_id | integer | NOT NULL, FK -> memory.segments | Which segment |
| step | text | NOT NULL | 'observations' or 'relationships' |
| batch_num | integer | | Which batch this was processed in |
| processed_at | timestamptz | default now() | |

**Constraints:** UNIQUE on (segment_id, step)
**Indexes:** `identity_processing_log_step_idx` on step

**Design note:** The UNIQUE constraint on (segment_id, step) means each segment
is processed at most once per step. The extraction pipeline checks this table
to skip already-processed segments, enabling safe resume after interruption.
