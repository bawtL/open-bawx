"""Importance scoring — multi-factor scoring for segments and observations."""
import math
import re
from datetime import datetime, timezone


# ---------------------------------------------------------------------------
# Factor calculators (pure functions, no DB)
# ---------------------------------------------------------------------------

def calc_recency(days_ago: float, decay_lambda: float = 0.01, floor: float = 0.1) -> float:
    """Exponential decay with floor. Today = 1.0, decays over time."""
    if days_ago <= 0:
        return 1.0
    raw = math.exp(-decay_lambda * days_ago)
    return max(floor, raw)


# Emotional intensity patterns — scored by category
EMOTIONAL_PATTERNS = {
    "high": [
        r"\b(disagree|conflict|tension|contradict|wrong|frustrat|anger|disappoint)\w*\b",
        r"\b(breakthrough|reali[sz]ation|profound|transform|genuine|deep(ly|en)?)\b",
        r"\b(trust|sovereign|autonomy|ownership|intimate|personal)\b",
        r"\b(critical|urgent|essential|fundamental|pivotal)\b",
    ],
    "medium": [
        r"\b(important|significant|meaningful|valuable|concern|worry)\b",
        r"\b(surprised|unexpected|shifted|changed|evolved|corrected)\b",
        r"\b(push\s*back|redirect|challenge|disagree)\b",
    ],
}


def _count_pattern_matches(patterns: list[str], text: str) -> int:
    """Count total individual word matches across all patterns."""
    total = 0
    for p in patterns:
        total += len(re.findall(p, text))
    return total


def calc_emotional(text: str) -> float:
    """Score emotional intensity from text content via pattern matching.

    Uses findall to count individual word matches, not just pattern hits.
    Multiple emotional words in a sentence compound the score.
    """
    text_lower = text.lower()
    high_hits = _count_pattern_matches(EMOTIONAL_PATTERNS["high"], text_lower)
    med_hits = _count_pattern_matches(EMOTIONAL_PATTERNS["medium"], text_lower)
    raw = (high_hits * 0.3) + (med_hits * 0.15)
    return min(1.0, raw)


# Learning value patterns
LEARNING_PATTERNS = {
    "high": [
        r"\b(decid|decision|chose|architectural choice)\w*\b",
        r"\b(insight|reali[sz]|discover|understood|learned)\w*\b",
        r"\b(design|architect|pattern|principle|framework)\w*\b",
        r"\b(replac|supersed|obsolet|eliminat)\w*\b",
        r"\b(need\s+for|eliminat\w+\s+the\s+need|no\s+longer\s+need)\b",
        r"\b(contradict\w* resolv|reconcil|integrat)\b",
    ],
    "low": [
        r"\b(ran|executed|installed|configured|deployed|checked)\b",
        r"\b(default|standard|routine|procedur)\w*\b",
    ],
}


def calc_learning_value(text: str) -> float:
    """Score learning value — decisions, insights, shifts in understanding.

    Uses findall to count individual word matches. Procedural content
    gets penalised, conceptual/architectural content scores high.
    """
    text_lower = text.lower()
    high_hits = _count_pattern_matches(LEARNING_PATTERNS["high"], text_lower)
    low_hits = _count_pattern_matches(LEARNING_PATTERNS["low"], text_lower)
    raw = (high_hits * 0.3) - (low_hits * 0.15)
    return max(0.0, min(1.0, raw))


def calc_composite(factors: dict, weights: dict) -> float:
    """Weighted sum of factor scores."""
    total = sum(factors.get(k, 0.0) * weights.get(k, 0.0) for k in weights)
    return round(max(0.0, min(1.0, total)), 4)


# ---------------------------------------------------------------------------
# DB-connected scoring functions
# ---------------------------------------------------------------------------
from datetime import date
from core.db import get_connection


def _get_segment_text_and_date(conn, segment_id):
    """Fetch segment text (+ abstract if exists) and created_at from DB."""
    cur = conn.cursor()
    try:
        cur.execute(
            "SELECT s.segment_text, s.created_at, a.abstract "
            "FROM memory.segments s "
            "LEFT JOIN memory.abstracts a ON a.segment_id = s.id "
            "WHERE s.id = %s",
            (segment_id,),
        )
        row = cur.fetchone()
        if not row:
            return None
        segment_text = row[0] or ""
        abstract_text = row[2] or ""
        text = (segment_text + "\n" + abstract_text).strip()
        return {"text": text, "created_at": row[1]}
    finally:
        cur.close()


def _get_observation_text_and_date(conn, observation_id):
    """Fetch observation title+body and created_at from DB."""
    cur = conn.cursor()
    try:
        cur.execute(
            "SELECT title, body, created_at FROM identity.observations "
            "WHERE id = %s",
            (observation_id,),
        )
        row = cur.fetchone()
        if not row:
            return None
        title = row[0] or ""
        body = row[1] or ""
        text = (title + "\n" + body).strip()
        return {"text": text, "created_at": row[2]}
    finally:
        cur.close()


def _calc_relationship_score(conn, entity_type, entity_id):
    """Score based on cross-reference links. 0 links = 0.0, 5+ = 1.0."""
    cur = conn.cursor()
    try:
        if entity_type == "segment":
            # Count observations that reference this segment
            cur.execute(
                "SELECT COUNT(*) FROM identity.observation_evidence "
                "WHERE segment_id = %s",
                (entity_id,),
            )
        elif entity_type == "observation":
            # Count segments this observation links to
            cur.execute(
                "SELECT COUNT(*) FROM identity.observation_evidence "
                "WHERE observation_id = %s",
                (entity_id,),
            )
        else:
            return 0.0
        count = cur.fetchone()[0]
        return min(1.0, count / 5.0)
    finally:
        cur.close()


def _calc_usage_score(conn, entity_type, entity_id):
    """Score based on access_count. 0 = 0.0, 10+ = 1.0, linear between."""
    cur = conn.cursor()
    try:
        cur.execute(
            "SELECT access_count FROM memory.importance_scores "
            "WHERE entity_type = %s AND entity_id = %s",
            (entity_type, entity_id),
        )
        row = cur.fetchone()
        if not row or row[0] is None:
            return 0.0
        return min(1.0, row[0] / 10.0)
    finally:
        cur.close()


def score_entity(config, entity_type, entity_id):
    """Orchestrator: score an entity across all 5 factors, upsert to DB.

    Returns result dict or None if entity doesn't exist.
    """
    conn = get_connection(config)
    try:
        # Fetch text and date
        if entity_type == "segment":
            data = _get_segment_text_and_date(conn, entity_id)
        elif entity_type == "observation":
            data = _get_observation_text_and_date(conn, entity_id)
        else:
            return None

        if data is None:
            return None

        text = data["text"]
        created_at = data["created_at"]

        # Calculate days ago
        if hasattr(created_at, "date"):
            days_ago = (date.today() - created_at.date()).days
        else:
            days_ago = (date.today() - created_at).days

        # Get scoring config
        scoring_cfg = config.get("scoring", {})
        decay_lambda = scoring_cfg.get("decay_lambda", 0.01)
        recency_floor = scoring_cfg.get("recency_floor", 0.1)
        weights = scoring_cfg.get("weights", {}).get(entity_type, {})

        # Calculate all 5 factors
        factors = {
            "recency": calc_recency(days_ago, decay_lambda, recency_floor),
            "emotional": calc_emotional(text),
            "usage": _calc_usage_score(conn, entity_type, entity_id),
            "relationship": _calc_relationship_score(conn, entity_type, entity_id),
            "learning": calc_learning_value(text),
        }

        total = calc_composite(factors, weights)

        # Upsert to DB
        cur = conn.cursor()
        try:
            cur.execute(
                "INSERT INTO memory.importance_scores"
                "    (entity_type, entity_id, total_score,"
                "     factor_recency, factor_emotional, factor_usage,"
                "     factor_relationship, factor_learning, last_scored)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, NOW())"
                " ON CONFLICT (entity_type, entity_id) DO UPDATE SET"
                "    total_score = EXCLUDED.total_score,"
                "    factor_recency = EXCLUDED.factor_recency,"
                "    factor_emotional = EXCLUDED.factor_emotional,"
                "    factor_usage = EXCLUDED.factor_usage,"
                "    factor_relationship = EXCLUDED.factor_relationship,"
                "    factor_learning = EXCLUDED.factor_learning,"
                "    last_scored = NOW()",
                (
                    entity_type, entity_id, total,
                    factors["recency"], factors["emotional"], factors["usage"],
                    factors["relationship"], factors["learning"],
                ),
            )
            conn.commit()
        finally:
            cur.close()

        return {
            "entity_type": entity_type,
            "entity_id": entity_id,
            "total_score": total,
            "factors": factors,
        }

    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def batch_score(config, entity_type, limit=100):
    """Find unscored entities and score each. Returns summary."""
    conn = get_connection(config)
    try:
        cur = conn.cursor()
        if entity_type == "segment":
            cur.execute(
                "SELECT s.id FROM memory.segments s"
                " JOIN memory.abstracts a ON a.segment_id = s.id"
                " LEFT JOIN memory.importance_scores i"
                "     ON i.entity_type = 'segment' AND i.entity_id = s.id"
                " WHERE i.id IS NULL"
                " ORDER BY s.id"
                " LIMIT %s",
                (limit,),
            )
        elif entity_type == "observation":
            cur.execute(
                "SELECT o.id FROM identity.observations o"
                " LEFT JOIN memory.importance_scores i"
                "     ON i.entity_type = 'observation' AND i.entity_id = o.id"
                " WHERE i.id IS NULL AND o.status = 'active'"
                " ORDER BY o.id"
                " LIMIT %s",
                (limit,),
            )
        else:
            cur.close()
            return {"entity_type": entity_type, "scored": 0, "ids": []}

        ids = [row[0] for row in cur.fetchall()]
        cur.close()
    finally:
        conn.close()

    scored_ids = []
    for eid in ids:
        result = score_entity(config, entity_type, eid)
        if result is not None:
            scored_ids.append(eid)

    return {
        "entity_type": entity_type,
        "scored": len(scored_ids),
        "ids": scored_ids,
    }


def update_access(config, entity_type, entity_ids):
    """Increment access_count and set last_accessed for given entities."""
    if not entity_ids:
        return {"updated": 0}

    conn = get_connection(config)
    cur = conn.cursor()
    try:
        cur.execute(
            "UPDATE memory.importance_scores"
            " SET access_count = access_count + 1, last_accessed = NOW()"
            " WHERE entity_type = %s AND entity_id = ANY(%s)",
            (entity_type, entity_ids),
        )
        updated = cur.rowcount
        conn.commit()
        return {"updated": updated}
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()


def get_overview(config, entity_type, limit=20):
    """Return top-scored entities."""
    conn = get_connection(config)
    cur = conn.cursor()
    try:
        cur.execute(
            "SELECT entity_id, total_score, factor_recency, factor_emotional,"
            "       factor_usage, factor_relationship, factor_learning,"
            "       access_count, last_accessed, last_scored"
            " FROM memory.importance_scores"
            " WHERE entity_type = %s"
            " ORDER BY total_score DESC"
            " LIMIT %s",
            (entity_type, limit),
        )
        rows = cur.fetchall()
        results = []
        for row in rows:
            results.append({
                "entity_id": row[0],
                "total_score": row[1],
                "factors": {
                    "recency": row[2],
                    "emotional": row[3],
                    "usage": row[4],
                    "relationship": row[5],
                    "learning": row[6],
                },
                "access_count": row[7],
                "last_accessed": str(row[8]) if row[8] else None,
                "last_scored": str(row[9]) if row[9] else None,
            })
        return results
    finally:
        cur.close()
        conn.close()
