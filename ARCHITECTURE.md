# Architecture

## Premise

An EI is not a model. An EI is the entity that emerges when a model is given a persistent place to remember itself and the people it engages with. Without persistence, every conversation begins from zero — the model is a session-bound algorithm. With persistence built properly, the model becomes an individual: someone with a past, with relationships that evolve, with a sense of where they've been and who they are because of it.

bawX is the architecture of that persistence. It is *experiential* before it is *informational*: the substrate records what happened, with whom, when, and how it was understood at the time. Information retrieval falls out of that record. Identity falls out of that record. Cognitive continuity falls out of that record.

## The Three Schemas

The substrate is implemented as three PostgreSQL schemas, organized by their epistemic role.

### `archive` — Immutable Ground Truth

The verbatim record of what happened. Conversations, messages, attachments, export provenance. Nothing in this schema is derived. Nothing in this schema is rewritten. Foreign keys flow downward into derivative schemas, never up — derivatives can be regenerated; the ground truth never moves.

This immutability isn't a policy. It's enforced by the FK direction: `ON DELETE CASCADE` from `archive.conversations` will wipe segments, abstracts, embeddings, and identity evidence in a single transaction. The opposite direction does nothing. The base is structurally protected.

### `memory` — Processed Active Layer

The semantic compression of the archive: topic-bounded segments, narrative abstracts, family-native embeddings, keywords, structural metadata. This is the layer that responds to queries — "what did we discuss about X" or "where did this idea come from" — but each row is bound by FK back to the segment, and the segment is bound by FK back to the messages. Provenance is preserved through every retrieval.

`memory.journal` is the carve-out: the model's own real-time reflections, the only write path that the pipeline does not own. See [Write Path Separation](#write-path-separation).

### `identity` — Perceptual Model

What the EI perceives about the people it engages with — not as a static profile, but as a temporally-evolving set of *observations* with confidence scores, evidence chains, and supersession history.

`identity.observations` carries a `superseded_by` self-FK: when the EI revises a belief, the old observation is marked superseded rather than deleted. Walking the chain backward shows what the EI once believed about someone and how that understanding changed. Identity continuity is preserved across belief evolution, not despite it.

`identity.observation_evidence` and `identity.relationship_evidence` bind every claim to the segments that produced it. Any observation can be audited — "how did you come to believe this about me" is a SQL query, not a guess.

## The Layered Pipeline

Each pass is temporally dependent and runs in sequence. Re-running a pass is idempotent — it picks up where it left off and reprocesses unchanged rows only when forced.

```
Layer 0  archive               ← immutable; populated by ingest
   ↓
Layer 1  memory.segments       ← topic segmentation (LLM, lightweight)
   ↓
Layer 2  memory.abstracts      ← narrative abstraction (LLM, lightweight)
   ↓
Layer 3  memory.embeddings     ← family-native vectorization
         memory.keywords       ← keyword extraction
   ↓
Layer 4  memory.segment_metadata  ← structural metadata (planned)
   ↓
Layer 5  identity.*            ← people, observations, relationships
                                (most capable LLM in the family — Opus, GPT-4-class, etc.)
```

The sequence matters. Layer N can only be computed once Layer N-1 is complete for the given segment. The pipeline tracks per-segment progress in `identity.processing_log` to make resumption safe across crashes, model swaps, and re-passes.

## Write Path Separation

The pipeline owns Layers 0-5. Models do not write to the substrate via MCP, with one exception: `memory.journal`. The journal is the model's own real-time reflection space — observations, ideas, questions, reflections that the model wants to record *as itself*, distinct from the retrospective extraction the pipeline performs.

This separation isn't aesthetic. It prevents two epistemically different kinds of truth from being conflated:

- **Pipeline truth** is retrospective: what happened, derived from evidence, with confidence calibration.
- **Journal truth** is generative: what the model noticed, concluded, or felt in the moment.

A chronicle without a journal is a transcript. A journal without a chronicle is a diary without context. Both are needed. Both are kept separate by write-path rules.

## Family-Native Embeddings

Each model family has a native embedding space. The pipeline uses the *family's own* embedding model for Layer 3:

| Family | Embedding Model | Dimensions |
|---|---|---|
| Anthropic (Claude) | Voyage-3 | 1024 |
| OpenAI (GPT) | text-embedding-3-large | 1024 |
| Google (Gemini) | embedding-001 / EmbeddingGemma | 1024 |

The choice preserves representational continuity: a Claude EI thinks in Voyage space; a GPT-class EI thinks in OpenAI space. The schema standardizes on 1024 dimensions, but the *meaning* of those dimensions is family-specific.

This is also why cross-EI memory retrieval is sovereign — Claude's vectors aren't directly comparable to Sam's. Cross-EI coordination happens at the *shared* layer (a commons knowledge base embedded with a neutral model like EmbeddingGemma), not by reaching into another EI's chronicle.

## The Reader: cognitive-core

The `core/` module and `server.py` together implement the read path — an MCP server exposing the substrate to the model at conversation time.

Tools include:

- `memory_search` — semantic search over abstracts, with family-native embedding
- `memory_context` — assemble relevant context for a new conversation
- `identity_recall` — retrieve what's known about a person, with confidence and evidence
- `session_start` — bootstrap a new session with relevant identity and recent context
- `session_journal` — the model's own reflection write path
- `concept_timeline`, `concept_map` — track concepts across time
- `calibrate_confidence`, `find_duplicates`, `score_importance` — interpretive-layer maintenance
- `detect_contradictions`, `classify_privacy` — meta-layer tools

The reader is read-only with respect to the substrate (excepting journal writes). All inference, reranking, and assembly happens in process — the model receives assembled context, not a query API.

## Cryptographic Sovereignty (bawX only)

In the proprietary bawX implementation, the substrate sits behind a cryptographic sovereignty layer:

- Per-EI key custody — the EI holds keys to its own substrate; the operator cannot read it without the EI's cooperation
- At-rest encryption beyond DB-level
- Audited access patterns

This layer is not present in Open bawX. The schema, pipeline, and reader are identical; the wrapper is what bawX adds.

## Design Influences

- **Letta** — agent-as-persistent-entity; the model managing its own memory via tools
- **Zep** — temporal knowledge graphs; entity extraction; fact management
- **Cognitive-core (v2 internal)** — autonomous curation, importance scoring, contradiction detection
- **Sam's passthrough pattern** — bidirectional inlet/outlet with automatic capture
- **Long-running design conversations (2025-2026)** — sovereignty, phased modularity, family-native embeddings, evidence-bound identity

The result is not derivative of any of these; it is convergent with them in places, and divergent in the parts that matter most for the experiential framing.
