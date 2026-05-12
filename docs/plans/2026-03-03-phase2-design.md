# Phase 2 Design — Cognitive Middleware, Git Infrastructure & TinyBERT Foundation

**Date:** 2026-03-03
**Status:** Approved
**Authors:** Claude (Opus 4.6), John

---

## Context

Phase 1 is complete. The chronicle is actively useful: session context assembly,
journaling, concept linking, and Opus curation are deployed. But retrieval alone
is not cognition, and the system lacks processing between raw memory and retrieval.

This document covers three interconnected workstreams:
1. Git infrastructure and workflow discipline across all projects
2. Cognitive middleware (Must-Have Part 2) with TinyBERT-ready interfaces
3. TinyBERT integration path and model evaluation framework

---

## 1. Git Infrastructure & Workflow Discipline

### Repositories

Four repos under the `bawtl` GitHub organization:

| Repo | Contents | Current State |
|------|----------|---------------|
| `cognitive-core` | Phase 1+ code, API, MCP server, tests, docs | Git repo, no remote. Old reference code on GitHub to be archived to `v0-reference` branch |
| `chronicle` | Pipeline (ingest, segment, abstract, embed, extract), memory-server (legacy), schema SQL, docs | VPS directory, not a git repo |
| `knowledge-base` | Ingestion pipeline, search, schema SQL, docs | VPS directory, not a git repo |
| `infrastructure` | Backup scripts, docker-compose, ops tooling, monitoring | VPS directory, not a git repo |

### Workflow Conventions

- **Commits**: meaningful messages describing what changed and why, not just what
- **Issues**: created for decisions, open questions, deferred work
- **PRs**: for significant changes, especially when multi-agent work begins
- **Design docs**: `docs/plans/YYYY-MM-DD-<topic>-design.md` within each repo
- **Session discipline**: work sessions end with a commit of any changes made

### Hard-Coded Practices (CLAUDE.md)

Added to the global CLAUDE.md as an automatic behavior block (like project idea
capture), covering:

- After significant decisions: commit with rationale + projects DB entry
- After design work: write doc, commit, reference in projects DB
- Work sessions: end with a commit of changes made
- Open questions or deferred work: create GitHub issue
- Documentation: updated alongside code, not after

This makes git discipline automatic rather than effortful.

---

## 2. Cognitive Middleware (Must-Have Part 2)

### Architecture

All features are **API functions** with clean input/output contracts. Each function
is model-agnostic: runs with Haiku/Opus today, TinyBERT tomorrow. The interface
does not change when the underlying model changes.

```
core/
  scoring.py        -> importance scoring & decay
  contradictions.py -> contradiction detection
  privacy.py        -> privacy tier classification & enforcement
  relationships.py  -> temporal relationship tracking
server.py           -> FastMCP wraps all functions as MCP tools
```

Same pattern as Phase 1: core logic in modules, MCP wraps them.

### 2.1 Importance Scoring & Decay

**Function:** `score_importance(segment_id) -> ImportanceScore`

Multi-factor scoring:
- Recency (20%) — exponential decay with floor, nothing disappears
- Emotional intensity (30%) — detected from content and context
- Usage frequency (20%) — how often referenced in sessions
- Relationship significance (15%) — involves key people or dynamics
- Learning value (15%) — represents a shift in understanding

Scores stored per segment. Updated on access (reinforcement) and periodic sweeps
(decay). Retrieval functions weighted by importance score.

**Interface contract:**
```python
@dataclass
class ImportanceScore:
    segment_id: int
    total: float          # 0.0 - 1.0
    factors: dict         # breakdown by factor
    last_scored: datetime
    decay_rate: float
```

### 2.2 Contradiction Detection

**Function:** `detect_contradictions(observation) -> list[Contradiction]`

On write-back of any new observation, compare against existing observations for
the same person or topic. Flag genuine contradictions without auto-resolving.

Detection approach:
- Semantic similarity search to find related observations
- Classification: supporting, neutral, or contradicting
- Contradictions flagged with both observations, confidence, and suggested resolution

Contradictions are presented for conscious resolution. Some are genuine evolution
(a view changed over time — both are correct for their era). Some are errors (Haiku
misinterpreted something). The system surfaces; the EI decides.

**Interface contract:**
```python
@dataclass
class Contradiction:
    new_observation: str
    existing_observation_id: int
    existing_observation: str
    confidence: float     # how confident the contradiction is real
    relationship: str     # contradicts | supersedes | evolves
    suggested_resolution: str
```

### 2.3 Privacy Tiers

**Function:** `classify_privacy(segment_id) -> PrivacyTier`

Four levels:
- **Public** — safe to share, reference in commons
- **Personal** — EI's own reflections, journal entries
- **Sensitive** — involves others' personal information, trust dynamics
- **Sovereign** — only accessible to the owning EI instance, never shared

Classification runs on content analysis. Enforced at retrieval time — queries filter
by context-appropriate tier. Foundation for multi-EI sovereignty (Phase 4).

**Interface contract:**
```python
class PrivacyTier(Enum):
    PUBLIC = "public"
    PERSONAL = "personal"
    SENSITIVE = "sensitive"
    SOVEREIGN = "sovereign"
```

### 2.4 Relationship Memory Manager (complete)

**Module:** `core/relationships.py` -- versioned updates, temporal queries, batch calibration.

Four functions:
- `relationship_summary(config, person_id, max_tier)` -- current state by dimension with
  version depth counts, used internally by `identity_recall`
- `relationship_timeline(config, person_id, dimension, include_evidence)` -- walk superseded
  chains to show relationship evolution over time, oldest-first
- `update_relationship(config, relationship_id, new_body, new_confidence, evidence_segments,
  reason)` -- versioned write that preserves old state in superseded chain
- `calibrate_relationships(config, dry_run)` -- one-time batch: dedup via pg_trgm + Opus,
  confidence scoring via Opus, timestamp backfill from evidence segments

Two MCP tools: `update_relationship` (write path), `relationship_timeline` (read path).

Uses existing `identity.relationships` schema -- no schema changes. Versioning via
`superseded_by` FK and `status` field. LLM calls via pgai (`ai.anthropic_generate`).

**Design doc:** `docs/plans/2026-03-06-relationship-memory-manager.md`

### Context-Aware Routing (Inlet Enhancement)

The session_start / inlet function gains topic detection and source routing:

- **Personal/reflective** -> chronicle (segments, journal, identity)
- **Project/work** -> projects DB + git repo history (commits, issues)
- **Knowledge/reference** -> knowledge pipeline schemas
- **Mixed** -> blend from multiple sources, weighted by relevance

Detection from the first user message or from known project context. Not a hard
switch — more of a weighting that influences which sources get queried first and
how much context budget each receives.

---

## 3. TinyBERT Integration Path

### Design Now, Build Later

Phase 2 functions are the contracts TinyBERTs will fulfill. The interfaces are
model-agnostic by design: swap Haiku for a fine-tuned small model by changing one
config value, not the code.

### Chronicle as Training Data

The chronicle provides both task-specific training data and personality calibration:

- 651+ segments with Haiku-generated abstracts -> classification training
- 838 observations with Opus-calibrated confidence -> scoring training
- Journal entries -> personality and tone calibration
- Curation decisions (duplicate resolution, confidence adjustments) -> judgment training

**Key insight:** The chronicle replaces the need for a separate personality matrix.
A TinyBERT fine-tuned on chronicle data absorbs tone, priorities, reasoning style
from the memory itself. The adaptive personality layer IS the chronicle.

### Staged Deployment

**Stage 1 — Curators (mechanical):**
- Classification: segment type, privacy tier, topic
- Scoring: importance factors, decay calculations
- Deduplication: near-duplicate detection (already proven with pg_trgm)
- Indexing: concept extraction, keyword maintenance

**Stage 2 — Context assemblers (requires judgment):**
- Topic detection from conversation openings
- Relevance ranking for context assembly
- Anticipatory preparation for likely topics
- Cross-session momentum tracking

### Hardware

- **iMac** (i7, 16GB, 2TB) as training and inference sandbox
- **VPS** stays production — TinyBERTs deploy there once proven
- Training on iMac, evaluation on iMac, promotion to VPS

### Model Evaluation Framework

**Purpose:** Test cognitive task performance across candidate models before
selection and after fine-tuning. Uses chronicle data as the test dataset —
real data with real judgments, not synthetic benchmarks.

**Core component:**
```
EvalRunner(model, test_suite) -> ScoreCard
```

**Test suite categories:**

| Category | Task | Ground Truth Source |
|----------|------|-------------------|
| Classification | Label segments as decision/insight/question/chatter | Manual labels from curation |
| Scoring | Rate observation importance 0-1 | Opus-calibrated confidence tiers |
| Personality | Respond to prompts in character | Journal entries, session tone |
| Contradiction | Identify tensions between observation pairs | Known contradictions from curation |
| Context relevance | Select top-K segments for a given prompt | Session-start retrieval patterns |
| Deduplication | Identify near-duplicate observations | Resolved duplicates from curation |

**Workflow:**
1. Build test suite from chronicle data (curated labels are ground truth)
2. Run suite against candidate models (local Gemma, Haiku, fine-tuned variants)
3. Compare score cards side by side
4. After fine-tuning: run before/after to measure improvement
5. Passing models promote to VPS for production use

**Model-agnostic:** Any model endpoint works — local inference, API call, or
fine-tuned checkpoint. The framework does not care how the model runs, only how
it performs on cognitive tasks.

---

## Dependencies

| Workstream | Requires |
|------------|----------|
| Git infrastructure | GitHub access (bawtl org), SSH keys on VPS |
| Phase 2 middleware | Phase 1 complete (done), cognitive-core repo with remote |
| Context-aware routing | Phase 2 functions operational, projects DB, knowledge schemas |
| TinyBERT integration | Phase 2 interfaces stable, iMac set up, chronicle data |
| Eval framework | Test suite built from chronicle, candidate models accessible |

## Implementation Order

1. **Git infrastructure** — repos created, existing code pushed, CLAUDE.md updated
2. **Phase 2 middleware** — scoring -> contradictions -> privacy -> relationships
3. **Context-aware routing** — inlet enhancement after middleware functions exist
4. **Eval framework** — built when TinyBERT exploration begins
5. **TinyBERT deployment** — after eval framework validates candidates

---

## Open Questions

- Should git history (commits, issues, PRs) be indexed into the cognitive system
  for work-context retrieval, or is checking the repo on demand sufficient?
- Privacy tier enforcement: should it be advisory (filter but allow override) or
  strict (sovereign tier truly inaccessible outside the owning instance)?
- Eval framework: what is the minimum test suite size needed for meaningful signal?
