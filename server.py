#!/usr/bin/env python3
"""
EI Cognitive Core — MCP Server
================================
Absorbs and extends the memory-server.
Tools: memory_search, identity_recall, memory_context,
       session_start, session_journal, concept_timeline, concept_map,
       calibrate_confidence, apply_confidence_calibration, find_duplicates,
       score_importance, importance_overview, detect_contradictions,
       contradiction_overview, classify_privacy, privacy_overview.
"""

from mcp.server.fastmcp import FastMCP
from core.config import load_config
from core.context import session_start as _session_start
from core.journal import session_journal as _session_journal
from core.concepts import concept_timeline as _concept_timeline, concept_map as _concept_map
from core.curation import (
    calibrate_confidence as _calibrate_confidence,
    apply_confidence_calibration as _apply_confidence_calibration,
    find_duplicates as _find_duplicates,
    calibrate_observations as _calibrate_observations,
)
from core.scoring import (
    score_entity as _score_entity,
    batch_score as _batch_score,
    get_overview as _get_overview,
)
from core.contradictions import (
    detect_for_observation as _detect_for_observation,
    batch_detect as _batch_detect,
    get_unresolved as _get_unresolved,
    auto_resolve as _auto_resolve,
    resolve_contradiction as _resolve_contradiction,
    batch_embed_observations as _batch_embed_observations,
)
from core.search import (
    memory_search as _memory_search,
    identity_recall as _identity_recall,
    memory_context as _memory_context,
)
from core.privacy import classify_entity as _classify_entity
from core.privacy import batch_classify as _batch_classify
from core.privacy import reclassify_entity as _reclassify_entity
from core.privacy import privacy_overview as _privacy_overview
import json
from core.relationships import update_relationship as _update_relationship
from core.relationships import relationship_timeline as _relationship_timeline

CONFIG = load_config()

mcp = FastMCP(CONFIG["server"]["name"])


# =============================================================================
# Migrated tools — identical signatures to memory-server
# =============================================================================

@mcp.tool()
def memory_search(
    query: str,
    limit: int = 0,
    keywords: list[str] | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    max_tier: int = -1,
) -> list[dict]:
    """Search the EI's memory by meaning. Returns conversation segments
    ranked by semantic similarity to the query.

    Args:
        query: Natural language search query
        limit: Max results (0 = use default from config)
        keywords: Optional keyword filter — segments must match at least one
        date_from: Optional ISO date lower bound (e.g. '2025-08-01')
        date_to: Optional ISO date upper bound (e.g. '2026-03-01')
    """
    tier = max_tier if max_tier >= 0 else None
    return _memory_search(CONFIG, query=query, limit=limit, keywords=keywords,
                          date_from=date_from, date_to=date_to, max_tier=tier)


@mcp.tool()
def identity_recall(
    person_id: int = 0,
    observation_type: str | None = None,
    domain: str | None = None,
    tag: str | None = None,
    dimension: str | None = None,
    include_evidence: bool = False,
    max_tier: int = -1,
) -> dict:
    """Query the EI's knowledge about a person — observations, traits,
    preferences, and relationship dynamics.

    Args:
        person_id: Person to query (0 = use default from config)
        observation_type: Filter observations by type (e.g. 'preference', 'trait')
        domain: Filter observations by domain (e.g. 'tools', 'communication')
        tag: Filter observations by tag
        dimension: Filter relationships by dimension (e.g. 'trust', 'intellectual_dynamic')
        include_evidence: If true, include source segment references
    """
    tier = max_tier if max_tier >= 0 else None
    return _identity_recall(CONFIG, person_id=person_id, observation_type=observation_type,
                            domain=domain, tag=tag, dimension=dimension,
                            include_evidence=include_evidence, max_tier=tier)


@mcp.tool()
def memory_context(
    topic: str,
    limit: int = 5,
    max_tier: int = -1,
) -> dict:
    """Get a structured context briefing for a topic. Combines semantic memory
    search with related identity observations.

    Args:
        topic: Topic to gather context about
        limit: Number of memory segments to include
    """
    tier = max_tier if max_tier >= 0 else None
    return _memory_context(CONFIG, topic=topic, limit=limit, max_tier=tier)


# =============================================================================
# Phase 1.2: Session Context Assembly
# =============================================================================

@mcp.tool()
def session_start(
    person_id: int = 0,
    topic_hint: str | None = None,
    days: int = 0,
    max_tier: int = -1,
) -> dict:
    """Assemble context for session start — the EI waking up.

    Call at the beginning of a session to receive a briefing with recent
    conversational context, identity awareness, and the EI's own recent
    thoughts. Optionally pass a topic hint to include targeted memory recall.

    Args:
        person_id: Who is this session with (0 = default from config)
        topic_hint: Optional topic to include targeted memory recall
        days: How many days of recent conversations (0 = config default)
    """
    tier = max_tier if max_tier >= 0 else None
    return _session_start(CONFIG, person_id=person_id, topic_hint=topic_hint, days=days, max_tier=tier)


# =============================================================================
# Phase 1.1: Write-Back / Journaling
# =============================================================================

@mcp.tool()
def session_journal(
    entries: list[dict],
    person_id: int = 0,
) -> dict:
    """Write journal entries — the EI's own thoughts, observations, ideas.

    Call at session end or significant moments to record distilled memories.
    Each entry should be a self-contained thought, not raw transcript.
    The EI decides what matters enough to remember.

    Args:
        entries: List of entries, each with:
            - entry_type: 'summary' | 'observation' | 'idea' | 'reflection' | 'question'
            - title: Short label (optional)
            - body: The thought, stated clearly and self-contained
        person_id: Who this session was with (0 = default from config)
    """
    return _session_journal(CONFIG, entries=entries, person_id=person_id)


# =============================================================================
# Phase 1.3: Cross-Segment Concept Linking
# =============================================================================

@mcp.tool()
def concept_timeline(
    concept: str,
    limit: int = 20,
) -> dict:
    """Trace how a concept appears and evolves across conversations over time.

    Shows every mention of a concept in chronological order with the
    conversational context of each appearance. Useful for understanding
    how ideas developed — e.g. how 'sovereignty' shifted from philosophical
    abstraction to concrete data architecture over months of conversation.

    Args:
        concept: The concept to trace (e.g. 'sovereignty', 'TinyBERT')
        limit: Maximum mentions to return
    """
    return _concept_timeline(CONFIG, concept=concept, limit=limit)


@mcp.tool()
def concept_map(
    min_mentions: int = 5,
    limit: int = 50,
) -> dict:
    """Get the most frequently discussed concepts across the chronicle.

    Returns concepts ranked by mention frequency with date ranges,
    useful for understanding what the EI's conversations have centered on.

    Args:
        min_mentions: Minimum mentions to include a concept
        limit: Maximum concepts to return
    """
    return _concept_map(CONFIG, min_mentions=min_mentions, limit=limit)


# =============================================================================
# Phase 1.4: Opus Curation
# =============================================================================

@mcp.tool()
def calibrate_confidence() -> dict:
    """Preview confidence adjustments for identity observations.

    Calculates what each observation's confidence should be based on
    evidence count and recency, without applying changes. Use this to
    inspect before applying with apply_confidence_calibration.
    """
    return _calibrate_confidence(CONFIG)


@mcp.tool()
def apply_confidence_calibration() -> dict:
    """Apply confidence calibration to all active observations.

    Updates confidence scores based on evidence count and recency.
    Run calibrate_confidence first to preview changes.
    """
    return _apply_confidence_calibration(CONFIG)


@mcp.tool()
def find_duplicates(
    similarity_threshold: float = 0.8,
) -> list[dict]:
    """Find observations with very similar titles that may be duplicates.

    Uses trigram similarity to detect near-duplicate observations that
    should be merged or deduplicated. Returns pairs with similarity scores.

    Args:
        similarity_threshold: Minimum title similarity (0-1, default 0.8)
    """
    return _find_duplicates(CONFIG, similarity_threshold=similarity_threshold)


# =============================================================================


@mcp.tool()
def calibrate_observations(
    dry_run: bool = True,
) -> dict:
    """Three-phase observation calibration: semantic dedup, confidence scoring, timestamps.

    Phase 1: Opus-driven semantic deduplication across domains.
    Phase 2: Haiku confidence scoring based on evidence depth/breadth.
    Phase 3: Timestamp backfill from evidence links.

    Run with dry_run=True first to preview, then dry_run=False to apply.

    Args:
        dry_run: If True, preview changes without applying (default True)
    """
    return _calibrate_observations(CONFIG, dry_run=dry_run)


# =============================================================================
# Phase 2.1: Importance Scoring
# =============================================================================

@mcp.tool()
def score_importance(
    entity_type: str,
    entity_id: int = 0,
    batch: bool = False,
    limit: int = 100,
) -> dict:
    """Score the importance of a memory segment or identity observation.

    Can score a single entity by ID or batch-score unscored entities.
    Importance is calculated from five factors: recency, emotional intensity,
    usage frequency, relationship significance, and learning value.

    Args:
        entity_type: segment or observation
        entity_id: ID to score (ignored if batch=True)
        batch: If True, score unscored entities up to limit
        limit: Max entities to score in batch mode
    """
    if batch:
        return _batch_score(CONFIG, entity_type=entity_type, limit=limit)
    if entity_id <= 0:
        return {"error": "Provide entity_id or set batch=True"}
    result = _score_entity(CONFIG, entity_type=entity_type, entity_id=entity_id)
    if result is None:
        return {"error": f"{entity_type} {entity_id} not found"}
    return result


@mcp.tool()
def importance_overview(
    entity_type: str = "segment",
    limit: int = 20,
    min_score: float = 0.0,
) -> dict:
    """View top-scored entities by importance.

    Returns the highest-importance segments or observations, useful for
    understanding what the EI considers most significant in its memory.

    Args:
        entity_type: segment or observation
        limit: Maximum entities to return
        min_score: Minimum importance score to include
    """
    results = _get_overview(CONFIG, entity_type=entity_type, limit=limit)
    if min_score > 0:
        results = [r for r in results if r.get("total_score", 0) >= min_score]
    return {"entity_type": entity_type, "count": len(results), "entities": results}


# =============================================================================
# Phase 2.2: Contradiction Detection
# =============================================================================

@mcp.tool()
def detect_contradictions(
    observation_id: int = 0,
    batch: bool = False,
    limit: int = 50,
) -> dict:
    """Detect contradictions between identity observations.

    Finds observations that contradict, supersede, or represent evolution
    from existing observations. Uses embedding similarity to find candidates
    and Haiku to classify relationships.

    Args:
        observation_id: Check this specific observation (ignored if batch=True)
        batch: If True, scan unexamined observations up to limit
        limit: Max observations to process in batch mode
    """
    if batch:
        return _batch_detect(CONFIG, limit=limit)
    if observation_id <= 0:
        return {"error": "Provide observation_id or set batch=True"}
    return _detect_for_observation(CONFIG, observation_id)


@mcp.tool()
def contradiction_overview(
    status: str = "unresolved",
    limit: int = 20,
    auto_resolve_first: bool = False,
) -> dict:
    """View detected contradictions and optionally auto-resolve clear cases.

    Shows contradictions prioritised by severity: contradicting first,
    then evolving, then superseding. Use auto_resolve_first to dismiss
    supporting/neutral pairs and resolve high-confidence superseding before
    viewing remaining issues.

    Args:
        status: Filter by status ('unresolved', 'resolved', 'dismissed')
        limit: Maximum contradictions to return
        auto_resolve_first: If True, run auto-resolution before returning results
    """
    if auto_resolve_first:
        auto_result = _auto_resolve(CONFIG)
    else:
        auto_result = None

    results = _get_unresolved(CONFIG, limit=limit)
    response = {"status_filter": status, "count": len(results), "contradictions": results}
    if auto_result:
        response["auto_resolved"] = auto_result
    return response


# =============================================================================
# Phase 2.3: Privacy Tiers
# =============================================================================

@mcp.tool()
def classify_privacy(
    entity_type: str = "",
    entity_id: int = 0,
    batch: bool = False,
    limit: int = 100,
    tier: int = -1,
    reason: str = "",
) -> dict:
    """Classify privacy tier for chronicle entities.

    For single entity: provide entity_type and entity_id.
    For batch: set batch=True with entity_type.
    For manual reclassification: provide tier (0-3) and reason.
    """
    if tier >= 0 and entity_id > 0:
        return _reclassify_entity(CONFIG, entity_type, entity_id, tier, reason)
    if batch:
        return _batch_classify(CONFIG, entity_type, limit=limit)
    if entity_id > 0:
        return _classify_entity(CONFIG, entity_type, entity_id)
    return {"error": "Provide entity_type with entity_id or batch=True"}


@mcp.tool()
def privacy_overview() -> dict:
    """View privacy tier distribution across all entity types."""
    return _privacy_overview(CONFIG)




# =============================================================================
# Phase 2.4: Relationship Memory Manager
# =============================================================================

@mcp.tool()
def update_relationship(
    relationship_id: int,
    new_body: str,
    new_confidence: float,
    reason: str,
    evidence_segments: list[int] | None = None,
) -> str:
    """Update a relationship to reflect how it has evolved.

    Creates a new version of the relationship, marking the old one as
    superseded. Preserves the full history chain.

    Args:
        relationship_id: ID of the active relationship being updated.
        new_body: Updated description reflecting the new understanding.
        new_confidence: Confidence in the new state (0.0-1.0).
        reason: Why this supersedes the previous version.
        evidence_segments: Segment IDs supporting the change (optional).

    Returns JSON: {new_id, superseded_id, chain_depth, dimension, reason}
    """
    result = _update_relationship(
        CONFIG, relationship_id, new_body, new_confidence,
        evidence_segments or [], reason
    )
    return json.dumps(result)


@mcp.tool()
def relationship_timeline(
    person_id: int,
    dimension: str = "",
    include_evidence: bool = False,
) -> str:
    """Show how a relationship has evolved over time.

    Walks the superseded chain to return the full history of a relationship
    dimension, oldest version first.

    Args:
        person_id: The person whose relationships to query.
        dimension: Filter to a specific dimension (e.g. 'trust', 'rapport').
                   Empty string means all dimensions.
        include_evidence: Whether to attach supporting evidence segments.

    Returns JSON array of relationship states, oldest-first.
    """
    dim = dimension if dimension else None
    result = _relationship_timeline(CONFIG, person_id, dim, include_evidence)
    # Serialise datetime objects
    for entry in result:
        for key in ("first_observed", "last_reinforced"):
            if entry.get(key) is not None and not isinstance(entry[key], str):
                entry[key] = entry[key].isoformat()
    return json.dumps(result)


# =============================================================================
# Entry point
# =============================================================================

if __name__ == "__main__":
    mcp.run(transport="stdio")
