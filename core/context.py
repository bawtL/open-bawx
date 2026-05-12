"""Session context assembly — the EI waking up."""
from datetime import date, timedelta

from core.db import get_connection
from core.search import memory_search, identity_recall
from core.contradictions import get_unresolved


def session_start(
    config: dict,
    person_id: int = 0,
    topic_hint: str | None = None,
    days: int = 0,
    max_tier: int | None = None,
) -> dict:
    """Assemble context for session start.

    Not a dashboard. Not a status report. The EI arriving present —
    knowing who it's with, what they've been talking about, and
    what's been on its own mind.

    Args:
        config: Application config dict
        person_id: Who is this session with (0 = default from config)
        topic_hint: Optional topic to include targeted memory recall
        days: How many days of recent conversations (0 = config default)
    """
    if person_id <= 0:
        person_id = config["defaults"]["person_id"]
    if days <= 0:
        days = config["defaults"].get("context_days", 7)
    if max_tier is None:
        max_tier = config.get("privacy", {}).get("session_max_tier", 1)

    obs_limit = config["defaults"].get("context_observations_limit", 10)
    rel_limit = config["defaults"].get("context_relationships_limit", 5)
    recent_limit = config["defaults"].get("context_recent_limit", 5)

    # Who am I talking to, and how do we relate?
    identity_data = identity_recall(config, person_id=person_id, max_tier=max_tier)

    # What have we been talking about lately?
    recent = _get_recent_conversations(config, days=days, limit=recent_limit)

    # What's been on my mind?
    own_thoughts = _get_own_recent_thoughts(config, person_id=person_id, days=days, max_tier=max_tier)

    # If there's a topic, what do I remember about it?
    topic_context = None
    if topic_hint:
        topic_results = memory_search(config, query=topic_hint, limit=5, max_tier=max_tier)
        topic_context = topic_results if topic_results else []

    # Any unresolved contradictions I should know about?
    unresolved_contradictions = _get_unresolved_for_session(config)

    return {
        "person": identity_data["person"],
        "briefing_date": str(date.today()),
        "recent_conversations": recent,
        "identity": {
            "key_observations": [
                {
                    "title": o["title"],
                    "body": o["body"],
                    "type": o["type"],
                    "domain": o.get("domain"),
                    "confidence": o["confidence"],
                }
                for o in identity_data["observations"][:obs_limit]
            ],
            "relationship": [
                {
                    "dimension": r["dimension"],
                    "title": r["title"],
                    "body": r["body"],
                    "confidence": r["confidence"],
                }
                for r in identity_data["relationships"][:rel_limit]
            ],
        },
        "own_recent_thoughts": own_thoughts,
        "topic_context": topic_context,
        "unresolved_contradictions": unresolved_contradictions,
    }



def _get_unresolved_for_session(config: dict) -> list[dict]:
    """Get unresolved contradictions for session briefing.
    Graceful if table doesn't exist yet."""
    try:
        return get_unresolved(config, limit=5)
    except Exception:
        return []


def _get_recent_conversations(config: dict, days: int, limit: int) -> list[dict]:
    """Recent conversations with their first segment abstract."""
    cutoff = date.today() - timedelta(days=days)

    conn = get_connection(config)
    cur = conn.cursor()

    try:
        cur.execute("""
            SELECT
                c.id,
                c.name,
                c.created_at::date AS conversation_date,
                COALESCE(c.source, 'claude-ai') AS source,
                (
                    SELECT a.abstract
                    FROM memory.segments s
                    JOIN memory.abstracts a ON a.segment_id = s.id
                    WHERE s.conversation_id = c.id
                    ORDER BY s.segment_index
                    LIMIT 1
                ) AS first_abstract
            FROM archive.conversations c
            WHERE c.created_at >= %s
            ORDER BY c.created_at DESC
            LIMIT %s
        """, (str(cutoff), limit))

        return [
            {
                "date": str(row[2]),
                "name": row[1],
                "source": row[3],
                "abstract": row[4],
            }
            for row in cur.fetchall()
        ]

    finally:
        cur.close()
        conn.close()


def _get_own_recent_thoughts(config: dict, person_id: int, days: int, max_tier: int | None = None) -> list[dict]:
    """The EI's own journal entries from recent days.

    Returns empty list until the journal table exists (Phase 1.1).
    This lets session_start work before journaling is built.
    """
    conn = get_connection(config)
    cur = conn.cursor()

    try:
        cur.execute("""
            SELECT EXISTS (
                SELECT 1 FROM information_schema.tables
                WHERE table_schema = 'memory' AND table_name = 'journal'
            )
        """)
        if not cur.fetchone()[0]:
            return []

        cutoff = date.today() - timedelta(days=days)
        tier_clause = ""
        tier_params = []
        if max_tier is not None:
            tier_clause = " AND j.privacy_tier <= %s"
            tier_params = [max_tier]

        cur.execute(f"""
            SELECT j.session_date, j.entry_type, j.title, j.body
            FROM memory.journal j
            WHERE j.person_id = %s AND j.session_date >= %s{tier_clause}
            ORDER BY j.created_at DESC
            LIMIT 10
        """, [person_id, str(cutoff)] + tier_params)

        return [
            {
                "date": str(row[0]),
                "type": row[1],
                "title": row[2],
                "body": row[3],
            }
            for row in cur.fetchall()
        ]

    finally:
        cur.close()
        conn.close()
