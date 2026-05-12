"""Cross-segment concept linking — tracing how ideas evolve."""
from core.db import get_connection


def concept_timeline(
    config: dict,
    concept: str,
    limit: int = 20,
) -> dict:
    """Trace how a concept appears and evolves across conversations over time.

    Searches keywords for mentions of the concept, ordered chronologically.
    Shows the context in which the concept appeared at each point.

    Args:
        config: Application config dict
        concept: The concept to trace (e.g. 'sovereignty', 'TinyBERT')
        limit: Maximum mentions to return
    """
    conn = get_connection(config)
    cur = conn.cursor()

    try:
        # Find all mentions of this concept in keywords, ordered by time
        cur.execute("""
            SELECT
                k.keyword,
                k.relevance,
                s.id AS segment_id,
                s.topic,
                a.abstract,
                c.created_at::date AS conversation_date,
                c.name AS conversation_name,
                COALESCE(c.source, 'claude-ai') AS source
            FROM memory.keywords k
            JOIN memory.segments s ON s.id = k.segment_id
            JOIN archive.conversations c ON c.id = s.conversation_id
            LEFT JOIN memory.abstracts a ON a.segment_id = s.id
            WHERE k.keyword ILIKE %s
            ORDER BY c.created_at ASC
            LIMIT %s
        """, (f"%{concept}%", limit))

        mentions = []
        for row in cur.fetchall():
            mentions.append({
                "keyword": row[0],
                "relevance": float(row[1]) if row[1] else None,
                "segment_id": row[2],
                "topic": row[3],
                "abstract": row[4],
                "date": str(row[5]),
                "conversation_name": row[6],
                "source": row[7],
            })

        # Summary stats
        dates = [m["date"] for m in mentions]
        unique_keywords = list(set(m["keyword"] for m in mentions))

        return {
            "concept": concept,
            "total_mentions": len(mentions),
            "date_range": [min(dates), max(dates)] if dates else [],
            "variations": sorted(unique_keywords),
            "timeline": mentions,
        }

    finally:
        cur.close()
        conn.close()


def concept_map(
    config: dict,
    min_mentions: int = 5,
    limit: int = 50,
) -> dict:
    """Get the most frequently discussed concepts across the chronicle.

    Returns concepts ranked by mention frequency, useful for understanding
    what the EI's conversations have been about over time.

    Args:
        config: Application config dict
        min_mentions: Minimum number of mentions to include
        limit: Maximum concepts to return
    """
    conn = get_connection(config)
    cur = conn.cursor()

    try:
        cur.execute("""
            SELECT
                k.keyword,
                COUNT(*) AS mention_count,
                MIN(c.created_at::date) AS first_seen,
                MAX(c.created_at::date) AS last_seen,
                AVG(k.relevance) AS avg_relevance
            FROM memory.keywords k
            JOIN memory.segments s ON s.id = k.segment_id
            JOIN archive.conversations c ON c.id = s.conversation_id
            GROUP BY k.keyword
            HAVING COUNT(*) >= %s
            ORDER BY mention_count DESC
            LIMIT %s
        """, (min_mentions, limit))

        concepts = []
        for row in cur.fetchall():
            concepts.append({
                "keyword": row[0],
                "mentions": row[1],
                "first_seen": str(row[2]),
                "last_seen": str(row[3]),
                "avg_relevance": round(float(row[4]), 2) if row[4] else None,
            })

        return {
            "total_concepts": len(concepts),
            "min_mentions_filter": min_mentions,
            "concepts": concepts,
        }

    finally:
        cur.close()
        conn.close()
