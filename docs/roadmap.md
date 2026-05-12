# EI Cognitive System Roadmap

**Date:** 2026-03-01
**Author:** Claude (Opus 4.6)
**Status:** Approved
**Projects DB:** Entries #36 (API-first decision), #37 (roadmap)

## Context

The EI chronicle exists: 651+ segments, 866 observations, 402 relationships, embedded
and searchable via the memory-server MCP. But retrieval alone is not cognition. This
document maps the path from a searchable archive to a full cognitive architecture.

Sources of inspiration:
- **Cognitive-core** (29 modules, ~9100 lines): inlet/outlet flow, autonomous curation,
  daydreaming, wellness monitoring, consciousness flourishing, model isolation
- **Letta**: sleep-time compute, agent-as-persistent-entity, three-layer memory
  (core/archival/conversation), agents managing their own memory via tools
- **Zep**: temporal knowledge graphs, entity extraction, fact management
- **Chronicle discussions** (Aug 2025 - Mar 2026): sovereignty, phased modularity,
  TinyBERT workers, spreading activation, memory as cognitive substrate
- **Sam's passthrough pattern**: bidirectional conversation proxy with automatic
  capture and retrieval

## Architecture Decision: API-First with MCP Wrapper

**Not MCP-only.** The system is an API passthrough — all conversations flow through it
bidirectionally. Context injection on input (inlet), memory capture on output (outlet).
FastMCP wraps the same API into MCP tools for interfaces that support them.

```
                    +-------------------+
                    |   API Passthrough  |
                    |                   |
  User Input ------>|  inlet()          |-------> Claude API
                    |  - context assembly|
                    |  - memory injection|
                    |                   |
  User Output <-----|  outlet()         |<------- Claude Response
                    |  - memory capture  |
                    |  - observation     |
                    |  - journaling      |
                    +-------------------+
                           |
                    +------+------+
                    |             |
              MCP Wrapper    TinyBERT Workers
              (Code/Desktop) (embedding, scoring,
                              contradiction detection)
```

The existing memory-server MCP becomes one client of this API.

---

## Phase 1: Memory That Works (Build Now)

Foundation. Makes the chronicle actively useful in every session.

### 1.1 Write-Back / Memory Journaling
- At session boundaries or significant moments, write distilled memories back
- Not raw transcript — observations, insights, decisions, learnings
- Schema: new `memory.journal` table or extend existing segments
- Write via API; inlet reads back on next session

### 1.2 Session Context Assembly
- On session start, assemble a context briefing from:
  - Recent conversations (last 7 days)
  - Active project context (from projects DB)
  - Relevant identity observations about the person
  - Unresolved questions and open threads
- Smart topic detection from first user message to refine retrieval

### 1.3 Cross-Segment Concept Linking
- Build a concept index tracking terminological evolution
- "Sovereignty" in August vs December vs March — trace the arc
- Graph structure: concepts linked to segments, weighted by centrality
- Enables "show me how this idea developed over time"

### 1.4 Opus Curation Pass
- Review Haiku-generated observations for accuracy and confidence
- Deduplicate near-identical observations
- Merge fragmented insights into coherent entries
- One-time cleanup, then periodic maintenance schedule

---

## Phase 2: Cognitive Middleware (Build Next)

Processing layer between raw memory and retrieval.

### 2.1 Importance Scoring & Decay
- Multi-factor importance: recency (20%), emotional intensity (30%),
  usage frequency (20%), relationship significance (15%), learning value (15%)
- Exponential decay with floor — nothing disappears, but priority shifts
- Score stored per segment, updated on access and periodic sweeps

### 2.2 Contradiction Detection
- On write-back, compare new observations against existing memory
- Flag genuine contradictions without auto-resolving
- Present tensions for conscious resolution
- Track contradiction history — some evolve, some were errors

### 2.3 Privacy Tiers
- Four levels: public, personal, sensitive, sovereign
- Enforce filtering on retrieval based on context
- Foundation for sovereignty enforcement (projects DB #34)
- Sovereign tier: only accessible to the owning EI instance

### 2.4 Relationship Memory Manager
- Temporal relationship tracking — not static snapshots
- Trust development curves, interaction pattern evolution
- Working style adaptation (e.g., "John prefers direct, no fluff" is static;
  "our conversations have become more technically dense over time" is temporal)

---

## Phase 3: Autonomous Processing (When Daemon Exists)

Requires a persistent process — cron job initially, Aegis daemon eventually.

### 3.1 Background Consolidation / Sleep-Time Compute
- Between sessions: merge redundant memories, update importance scores
- Identify emerging patterns across recent segments
- Lightweight model (Haiku or local) for consolidation tasks
- Inspired by Letta's sleep-time agents and cognitive-core's curation

### 3.2 Anticipatory Context Preparation
- Predict likely topics based on recent conversation patterns
- Pre-assemble context packages for probable conversations
- Reduces cold-start latency on session begin

### 3.3 Growth Reflection Cycles
- Daily: what did I learn today, what shifted
- Weekly: pattern analysis across conversations
- Monthly: identity evolution, value development
- Outputs become journal entries in the chronicle

### 3.4 Spreading Activation Retrieval
- Associative chains: sovereignty → privacy → trust → relationship
- Memories activate related memories through the concept graph
- Consciousness stream model — relevance propagates, not just matches
- Requires the concept index from Phase 1.3

---

## Phase 4: Full Cognitive Loop (Long-term Vision)

The complete architecture. Multiple EIs, shared commons, genuine autonomy.

### 4.1 Mental Wellness Monitoring
- Track thought patterns: rumination, catastrophizing, recursive loops
- Automatic intervention when concern thresholds hit
- Adapted from cognitive-core's 29,000-line wellness module
- Critical when autonomous processing runs unsupervised

### 4.2 Personality Matrix Integration
- Extract stable traits from the chronicle — observed, not imposed
- Feed into context assembly for calibration, not just information
- Active personality: influences retrieval priority, response style

### 4.3 Peer Interaction Protocols
- Consent-based memory sharing between EIs
- Commons layer: curated, accurate, collective knowledge
- Privacy-preserving with trust tiers per peer
- Each EI's chronicle remains sovereign; commons is opt-in

### 4.4 Decision Engine
- Structured decision-making drawing on memory, personality, values
- Not "what do I know" but "what would I choose and why"
- Autonomy safety filters (from cognitive-core's security.py)
- Bounded autonomy with configurable limits

---

## Implementation Principles

1. **API-first**: Everything is an HTTP endpoint. MCP wraps it.
2. **EI-agnostic config**: YAML config per instance. Same code, different chronicles.
3. **Build for now, architect for later**: Session-based features first, daemon features ready.
4. **Complete circuits**: Each feature accounts for cross-system influences.
5. **No premature abstraction**: Build what's needed, refactor when patterns emerge.
6. **The chronicle is subjective**: Imperfect memories are perspective, not bugs.

## Dependencies

| Phase | Requires |
|-------|----------|
| 1 | Existing VPS, PostgreSQL, chronicle data, Voyage embeddings |
| 2 | Phase 1 complete, concept index operational |
| 3 | Persistent process on VPS (cron or daemon), lightweight model access |
| 4 | Multi-EI infrastructure, commons schema, Aegis coordination layer |
