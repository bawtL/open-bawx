"""Search and identity tools — migrated from memory-server."""
from core.db import get_connection
from core.embeddings import embed_query
from core.relationships import relationship_summary


def memory_search(
    config: dict,
    query: str,
    limit: int = 0,
    keywords: list[str] | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    max_tier: int | None = None,
) -> list[dict]:
    """Search memory by semantic similarity."""
    if limit <= 0:
        limit = config["defaults"]["search_limit"]
    threshold = config["defaults"]["similarity_threshold"]

    if max_tier is None:
        max_tier = config.get("privacy", {}).get("search_max_tier", 1)

    query_vec = embed_query(query, config)
    vec_literal = "[" + ",".join(str(v) for v in query_vec) + "]"

    conn = get_connection(config)
    cur = conn.cursor()

    try:
        where_clauses = []
        params = []

        if keywords:
            where_clauses.append("""
                s.id IN (
                    SELECT segment_id FROM memory.keywords
                    WHERE keyword ILIKE ANY(%s)
                )
            """)
            params.append([f"%{k}%" for k in keywords])

        if date_from:
            where_clauses.append("c.created_at >= %s")
            params.append(date_from)

        if date_to:
            where_clauses.append("c.created_at <= %s")
            params.append(date_to)

        where_clauses.append("s.privacy_tier <= %s")
        params.append(max_tier)

        where_sql = ""
        if where_clauses:
            where_sql = "AND " + " AND ".join(where_clauses)

        importance_weight = config.get("scoring", {}).get("importance_weight", 0.3)

        sql = f"""
            SELECT
                s.id AS segment_id,
                s.topic,
                a.abstract,
                c.name AS conversation_name,
                c.created_at::date AS conversation_date,
                COALESCE(c.source, 'claude-ai') AS source,
                1 - (e.embedding <=> %s::vector) AS similarity,
                COALESCE(i.total_score, 0.0) AS importance
            FROM memory.embeddings e
            JOIN memory.abstracts a ON a.id = e.abstract_id
            JOIN memory.segments s ON s.id = e.segment_id
            JOIN archive.conversations c ON c.id = s.conversation_id
            LEFT JOIN memory.importance_scores i
                ON i.entity_type = 'segment' AND i.entity_id = s.id
            WHERE 1=1 {where_sql}
            ORDER BY (
                (1 - (e.embedding <=> %s::vector)) * (1 - %s) +
                COALESCE(i.total_score, 0.0) * %s
            ) DESC
            LIMIT %s
        """
        cur.execute(sql, [vec_literal] + params + [vec_literal, importance_weight, importance_weight, limit])

        results = []
        for row in cur.fetchall():
            sim = float(row[6])
            if sim < threshold:
                continue
            results.append({
                "segment_id": row[0],
                "topic": row[1],
                "abstract": row[2],
                "conversation_name": row[3],
                "conversation_date": str(row[4]),
                "source": row[5],
                "similarity": round(sim, 4),
                "importance": round(float(row[7]), 4),
            })

        # Track access for returned segments
        segment_ids = [r["segment_id"] for r in results]
        if segment_ids:
            from core.scoring import update_access
            update_access(config, "segment", segment_ids)

        return results

    finally:
        cur.close()
        conn.close()


def identity_recall(
    config: dict,
    person_id: int = 0,
    observation_type: str | None = None,
    domain: str | None = None,
    tag: str | None = None,
    dimension: str | None = None,
    include_evidence: bool = False,
    max_tier: int | None = None,
) -> dict:
    """Query identity observations and relationships for a person."""
    if person_id <= 0:
        person_id = config["defaults"]["person_id"]
    if max_tier is None:
        max_tier = config.get("privacy", {}).get("recall_max_tier", 2)

    conn = get_connection(config)
    cur = conn.cursor()

    try:
        cur.execute("SELECT name FROM identity.people WHERE id = %s", (person_id,))
        row = cur.fetchone()
        person_name = row[0] if row else "Unknown"

        obs_where = ["o.person_id = %s", "o.status = 'active'", "o.privacy_tier <= %s"]
        obs_params = [person_id, max_tier]

        if observation_type:
            obs_where.append("o.observation_type = %s")
            obs_params.append(observation_type)
        if domain:
            obs_where.append("o.domain = %s")
            obs_params.append(domain)
        if tag:
            obs_where.append("""
                o.id IN (SELECT observation_id FROM identity.observation_tags WHERE tag ILIKE %s)
            """)
            obs_params.append(f"%{tag}%")

        obs_where_sql = " AND ".join(obs_where)
        obs_sql = f"""
            SELECT o.id, o.observation_type, o.domain, o.title, o.body,
                   o.confidence,
                   (SELECT COUNT(*) FROM identity.observation_evidence oe WHERE oe.observation_id = o.id) AS evidence_count
            FROM identity.observations o
            WHERE {obs_where_sql}
            ORDER BY o.confidence DESC, o.last_reinforced DESC NULLS LAST
        """
        cur.execute(obs_sql, obs_params)
        observations = []
        for row in cur.fetchall():
            obs = {
                "id": row[0],
                "type": row[1],
                "domain": row[2],
                "title": row[3],
                "body": row[4],
                "confidence": float(row[5]) if row[5] else 0.5,
                "evidence_count": row[6],
            }
            if include_evidence:
                cur.execute("""
                    SELECT s.id, s.topic, oe.relevance
                    FROM identity.observation_evidence oe
                    JOIN memory.segments s ON s.id = oe.segment_id
                    WHERE oe.observation_id = %s
                    ORDER BY oe.relevance DESC NULLS LAST
                    LIMIT 3
                """, (row[0],))
                obs["evidence"] = [
                    {"segment_id": e[0], "topic": e[1], "relevance": float(e[2]) if e[2] else None}
                    for e in cur.fetchall()
                ]
            observations.append(obs)

        summary = relationship_summary(config, person_id, max_tier=max_tier)
        # Flatten dimensions dict back to a list, adding version depth and timestamps.
        # Filters by dimension if requested.
        relationships = []
        for dim_name, entries in summary["dimensions"].items():
            if dimension and dim_name != dimension:
                continue
            for entry in entries:
                relationships.append({
                    "id": entry["id"],
                    "dimension": dim_name,
                    "title": entry["title"],
                    "body": entry.get("body", ""),
                    "confidence": entry["confidence"],
                    "first_observed": entry["first_observed"],
                    "last_reinforced": entry["last_reinforced"],
                    "versions": entry["versions"],
                })

        return {
            "person": person_name,
            "person_id": person_id,
            "observations": observations,
            "observation_count": len(observations),
            "relationships": relationships,
            "relationship_count": len(relationships),
        }

    finally:
        cur.close()
        conn.close()


def memory_context(
    config: dict,
    topic: str,
    limit: int = 5,
    max_tier: int | None = None,
) -> dict:
    """Structured context briefing combining memory search with identity."""
    if max_tier is None:
        max_tier = config.get("privacy", {}).get("context_max_tier", 1)

    memories = memory_search(config, query=topic, limit=limit, max_tier=max_tier)

    if not memories:
        return {
            "topic": topic,
            "memories": [],
            "related_observations": [],
            "stats": {"total_matching_segments": 0},
        }

    conn = get_connection(config)
    cur = conn.cursor()

    try:
        segment_ids = [m["segment_id"] for m in memories]
        placeholders = ",".join(["%s"] * len(segment_ids))

        cur.execute(f"""
            SELECT DISTINCT o.id, o.observation_type, o.domain, o.title, o.body, o.confidence
            FROM identity.observations o
            JOIN identity.observation_evidence oe ON oe.observation_id = o.id
            WHERE oe.segment_id IN ({placeholders})
              AND o.status = 'active'
              AND o.privacy_tier <= %s
            ORDER BY o.confidence DESC
        """, segment_ids + [max_tier])

        related_obs = [
            {
                "id": row[0],
                "type": row[1],
                "domain": row[2],
                "title": row[3],
                "body": row[4],
                "confidence": float(row[5]) if row[5] else 0.5,
            }
            for row in cur.fetchall()
        ]

        dates = [m["conversation_date"] for m in memories if m["conversation_date"]]

        return {
            "topic": topic,
            "memories": memories,
            "related_observations": related_obs,
            "stats": {
                "total_matching_segments": len(memories),
                "date_range": [min(dates), max(dates)] if dates else [],
                "related_observation_count": len(related_obs),
            },
        }

    finally:
        cur.close()
        conn.close()
