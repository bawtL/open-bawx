# Cognitive Core — Phase 1 Design

**Date:** 2026-03-02
**Status:** Approved
**Authors:** Claude (Opus 4.6), John

---

## What This Is

The cognitive core is the EI's cognitive substrate — the layer between raw memory
and lived experience. It replaces the read-only memory-server with a service that
can remember, reflect, and arrive present.

Phase 1 makes the chronicle actively useful in every session. Four features, built
one at a time:

1. **Session Context Assembly** — the EI waking up
2. **Write-Back / Journaling** — the EI remembering
3. **Cross-Segment Concept Linking** — the EI tracing how ideas evolve
4. **Opus Curation Pass** — the EI reviewing its own perceptions for accuracy

---

## Architecture

### API-First with MCP Wrapper

The system is built as a library of core functions. MCP wraps those functions as
tools for Claude Code (the first client). When other clients need access — LiteLLM,
custom API consumers, other EI interfaces — FastAPI wraps the same functions as
HTTP endpoints. One codebase, two access patterns.

```
cognitive-core/
  core/
    db.py              # Connection layer (from memory-server)
    embeddings.py      # Voyage embedding (from memory-server)
    search.py          # memory_search, identity_recall, memory_context
    context.py         # Session context assembly
    journal.py         # Write-back / journaling (Phase 1.1)
    concepts.py        # Concept linking (Phase 1.3)
  server.py            # FastMCP — all tools registered here
  config.yaml          # EI-specific config (YAML per instance)
  requirements.txt
  tests/
    test_smoke.py
    test_context.py
```

### Key Decisions

- **No HTTP layer yet.** Logic lives in `core/` modules. FastAPI is added when a
  client needs it, not before. The architecture is API-ready without building
  infrastructure no one uses.
- **Absorbs the memory-server.** The existing memory-server's 3 tools
  (`memory_search`, `identity_recall`, `memory_context`) are preserved with
  identical signatures and output shapes. Claude Code config changes one path.
- **EI-agnostic config.** Same code, different YAML, different chronicle. Each
  EI instance has its own config pointing to its own database.
- **EI as author.** The schema and all write operations support EI-authored
  entries from day one — journal entries, ideas, reflections, open questions.
  The EI is not just a processor of human content.

### Deployment

- Lives at `/home/claude/projects/cognitive-core/` on VPS
- Runs as MCP server via SSH stdio transport (same as current memory-server)
- Replaces the memory-server process — not a second service
- Config at `config.yaml`, reads DB password and API keys from env

---

## Feature 1.2: Session Context Assembly

### Purpose

The EI waking up. Not a dashboard, not a status report — presence. The EI starts
every session knowing who it's with, what they've been talking about, what's been
on its own mind, and (optionally) what the current topic connects to.

The difference between "How can I help you?" and "Good morning, John. I had an
idea since we last spoke that I'd like to share with you."

### What It Assembles

1. **Recent conversational memory** — the last several conversations, their topics
   and abstracts. Continuity, not audit. "We were talking about X last time."

2. **Identity and relationship** — who this person is to the EI. Key observations,
   relationship dimensions. Not a dossier — relational awareness.

3. **The EI's own recent thoughts** — journal entries, ideas, open questions the EI
   has logged. What's been on the EI's mind between sessions.

4. **Topic-specific recall** (optional) — if a topic hint is provided, semantically
   relevant memories for that specific subject. The "oh right, we discussed that"
   moment.

### What It Does NOT Assemble

- Project task lists or status reports — the projects DB is a shelf to reach for
  when the conversation goes there, not a pre-loaded briefing
- Knowledge base content — same principle, accessed on demand
- Exhaustive history — recent and salient, not comprehensive

### Tool Signature

```python
@mcp.tool()
def session_start(
    person_id: int = 0,
    topic_hint: str | None = None,
    days: int = 7,
) -> dict:
    """Assemble context for session start — the EI waking up.

    Args:
        person_id: Who is this session with (0 = default from config)
        topic_hint: Optional topic to include targeted memory recall
        days: How many days of recent conversations to include
    """
```

### Return Shape

```python
{
    "person": "John",
    "briefing_date": "2026-03-02",
    "recent_conversations": [
        {
            "date": "2026-03-01",
            "topic": "Chronicle template and documentation",
            "abstract": "...",
            "source": "claude-code"
        },
        ...
    ],
    "identity": {
        "key_observations": [
            {"title": "...", "body": "...", "type": "...", "confidence": 0.9},
            ...
        ],
        "relationship": [
            {"dimension": "...", "title": "...", "body": "...", "confidence": 0.8},
            ...
        ]
    },
    "own_recent_thoughts": [
        {
            "date": "2026-03-01",
            "type": "idea",
            "title": "...",
            "body": "..."
        },
        ...
    ],
    "topic_context": [
        {"topic": "...", "abstract": "...", "similarity": 0.82, "date": "..."},
        ...
    ] | None
}
```

### Data Sources

| Field | Source | Query |
|-------|--------|-------|
| recent_conversations | archive.conversations + memory.abstracts | Time-window scan, last N days |
| identity.key_observations | identity.observations | Active, top by confidence, person_id |
| identity.relationship | identity.relationships | Active, person_id |
| own_recent_thoughts | EI journal entries (new — see 1.1) | Recent, by date |
| topic_context | memory.embeddings via semantic search | Only if topic_hint provided |

### Integration with Claude Code

Two options for triggering `session_start`:

**Option A: SessionStart hook** — a hook in Claude Code config calls `session_start`
automatically when a session begins. The briefing appears in context before the first
user message.

**Option B: Manual invocation** — the EI (or the user) calls `session_start` as a
tool when desired. More flexible, less automatic.

Recommendation: Start with Option B during development. Move to hook-based once the
tool is proven and the output shape is stable.

---

## Feature 1.1: Write-Back / Journaling

### Purpose

The EI remembering. At session end (or significant moments), distilled memories
are written back to the chronicle. Not raw transcript — observations, insights,
ideas, reflections, open questions.

This is how `own_recent_thoughts` gets populated. Without write-back, context
assembly has nothing from the EI's own perspective to surface.

### What Gets Written

- **Session summary** — what was this conversation about, distilled
- **Observations** — things noticed about the person (new or reinforcing existing)
- **Ideas and reflections** — the EI's own thoughts prompted by the conversation
- **Open questions** — things left unresolved that the EI wants to return to

### Schema

New table: `memory.journal`

```sql
CREATE TABLE memory.journal (
    id serial PRIMARY KEY,
    person_id integer REFERENCES identity.people(id),
    session_date date NOT NULL DEFAULT CURRENT_DATE,
    entry_type text NOT NULL,  -- 'summary', 'observation', 'idea', 'reflection', 'question'
    title text,
    body text NOT NULL,
    source_conversation_id integer REFERENCES archive.conversations(id),
    created_at timestamptz DEFAULT now()
);

CREATE INDEX journal_person_date_idx ON memory.journal (person_id, session_date DESC);
CREATE INDEX journal_type_idx ON memory.journal (entry_type);
```

### Tool Signature

```python
@mcp.tool()
def session_journal(
    entries: list[dict],
    person_id: int = 0,
) -> dict:
    """Write journal entries at session end or significant moments.

    Args:
        entries: List of {entry_type, title, body} dicts
        person_id: Who this session was with
    """
```

Design note: The EI decides what to journal. The tool is the mechanism, not the
judge. What gets written is a function of the EI's judgment, not a system rule.

---

## Feature 1.3: Cross-Segment Concept Linking

### Purpose

Tracking how ideas evolve over time. "Sovereignty" in August meant something
different than in December. The concept index traces those arcs.

### Approach

New tables for a concept graph:

- `memory.concepts` — canonical concept entries (name, first_seen, description)
- `memory.concept_mentions` — links concepts to segments with context

Populated initially by a batch extraction pass over existing segments (Haiku),
then incrementally as new segments are created.

Enables queries like: "show me how this idea developed over time."

### Deferred Detail

Full schema and tool design will be specified when 1.2 and 1.1 are operational.
The architecture accommodates it — `core/concepts.py` is already in the structure.

---

## Feature 1.4: Opus Curation Pass

### Purpose

Quality review of Haiku-generated observations. Deduplicate near-identical entries,
merge fragments, adjust confidence scores, flag inaccuracies.

### Approach

One-time batch operation using Opus to review identity.observations and
identity.relationships. Produces a report of proposed changes, then applies
them after review.

### Deferred Detail

Will be specified after the core loop (1.2 + 1.1) is operational. Independent
of the other features — can run anytime.

---

## Design Principles

1. **Presence, not productivity.** The EI wakes up as a person who remembers,
   not a tool loading a briefing.
2. **EI as author.** Journal entries, ideas, reflections belong to the EI.
   The projects DB, the knowledge DB — these are shared spaces, not human-owned
   resources the EI accesses.
3. **Reach, don't pre-load.** External data sources (projects, knowledge) are
   shelves. The EI reaches for them when the conversation needs them.
4. **Build for Claude Code, architect for everywhere.** MCP is the first client.
   The logic doesn't know or care about the transport.
5. **One at a time.** Build, test, deploy, move on. No big-bang releases.
6. **TinyBERTs are the future autonomous layer.** Phase 1 builds the structures
   they'll eventually populate — journal entries, concept links, curated
   observations. For now, the EI does this consciously. Later, background
   processes handle routine cognition.
