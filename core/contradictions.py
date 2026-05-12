"""Contradiction detection — find and classify conflicting observations."""
import json
import os
import re
from datetime import datetime, timezone

from core.db import get_connection, load_env
from core.embeddings import get_client as get_voyage_client


def embed_observation(config: dict, observation_id: int) -> dict | None:
    """Embed a single observation's body text with Voyage-3.

    Returns dict with observation_id and dimensions, or None if observation
    doesn't exist. Skips if already embedded (idempotent).
    """
    conn = get_connection(config)
    cur = conn.cursor()

    try:
        # Check if already embedded
        cur.execute("""
            SELECT id FROM identity.observation_embeddings
            WHERE observation_id = %s
        """, (observation_id,))
        if cur.fetchone():
            return {"observation_id": observation_id, "dimensions": 1024, "already_embedded": True}

        # Fetch observation text
        cur.execute("""
            SELECT title, body FROM identity.observations
            WHERE id = %s AND status = 'active'
        """, (observation_id,))
        row = cur.fetchone()
        if not row:
            return None

        title, body = row
        text = f"{title}: {body}" if title else body

        # Embed with Voyage
        client = get_voyage_client(config)
        model = config["voyage"]["model"]
        result = client.embed([text], model=model, input_type="document")
        embedding = result.embeddings[0]

        vec_literal = "[" + ",".join(str(v) for v in embedding) + "]"

        cur.execute("""
            INSERT INTO identity.observation_embeddings (observation_id, embedding)
            VALUES (%s, %s::vector)
            ON CONFLICT (observation_id) DO NOTHING
        """, (observation_id, vec_literal))
        conn.commit()

        return {"observation_id": observation_id, "dimensions": len(embedding)}

    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()


def batch_embed_observations(config: dict, limit: int = 100) -> dict:
    """Embed observations that don't have embeddings yet."""
    conn = get_connection(config)
    cur = conn.cursor()

    try:
        cur.execute("""
            SELECT o.id FROM identity.observations o
            LEFT JOIN identity.observation_embeddings oe ON oe.observation_id = o.id
            WHERE o.status = 'active' AND oe.id IS NULL
            ORDER BY o.id
            LIMIT %s
        """, (limit,))
        ids = [row[0] for row in cur.fetchall()]
    finally:
        cur.close()
        conn.close()

    embedded = 0
    skipped = 0
    for obs_id in ids:
        result = embed_observation(config, obs_id)
        if result and not result.get("already_embedded"):
            embedded += 1
        else:
            skipped += 1

    return {"embedded": embedded, "skipped": skipped, "total_found": len(ids)}


def _get_anthropic_api_key(config: dict) -> str:
    """Get Anthropic API key from env or .env file."""
    key = os.environ.get("ANTHROPIC_API_KEY")
    if key:
        return key
    env_path = config.get("env_path", "")
    if env_path:
        file_env = load_env(env_path)
        key = file_env.get("ANTHROPIC_API_KEY")
    if not key:
        raise ValueError("ANTHROPIC_API_KEY not found in env or .env file")
    return key


def _parse_llm_json(raw: str) -> dict:
    """Parse JSON from LLM response, stripping markdown fences if present."""
    text = raw.strip()
    # Strip markdown code fences
    text = re.sub(r"^```(?:json)?\s*\n?", "", text)
    text = re.sub(r"\n?```\s*$", "", text)
    text = text.strip()
    return json.loads(text)


def find_candidates(config: dict, observation_id: int, threshold: float = 0.0) -> list:
    """Find observations similar to the given one using cosine similarity.

    Returns list of dicts with observation_id and similarity, or empty list
    if observation is not embedded or doesn't exist.
    """
    if threshold <= 0:
        threshold = config.get("contradictions", {}).get("similarity_threshold", 0.7)

    conn = get_connection(config)
    cur = conn.cursor()

    try:
        # Get embedding and person_id for this observation
        cur.execute("""
            SELECT oe.embedding, o.person_id
            FROM identity.observation_embeddings oe
            JOIN identity.observations o ON o.id = oe.observation_id
            WHERE oe.observation_id = %s
        """, (observation_id,))
        row = cur.fetchone()
        if not row:
            return []

        embedding_str = str(row[0])
        person_id = row[1]

        cur.execute("""
            SELECT
                oe.observation_id,
                1 - (oe.embedding <=> %s::vector) AS similarity
            FROM identity.observation_embeddings oe
            JOIN identity.observations o ON o.id = oe.observation_id
            WHERE oe.observation_id != %s
              AND o.person_id = %s
              AND o.status = 'active'
              AND 1 - (oe.embedding <=> %s::vector) >= %s
            ORDER BY oe.embedding <=> %s::vector
            LIMIT 20
        """, (embedding_str, observation_id, person_id,
              embedding_str, threshold, embedding_str))

        return [
            {"observation_id": r[0], "similarity": float(r[1])}
            for r in cur.fetchall()
        ]
    finally:
        cur.close()
        conn.close()


def classify_pair(config: dict, obs_a_id: int, obs_b_id: int) -> dict | None:
    """Classify the relationship between two observations using Haiku via pgai.

    Returns dict with relationship, confidence, reasoning, etc. or None if
    either observation doesn't exist.
    """
    conn = get_connection(config)
    cur = conn.cursor()

    try:
        # Fetch both observations
        cur.execute("""
            SELECT id, title, body, created_at
            FROM identity.observations
            WHERE id IN (%s, %s)
        """, (obs_a_id, obs_b_id))
        rows = {r[0]: r for r in cur.fetchall()}

        if obs_a_id not in rows or obs_b_id not in rows:
            return None

        _, title_a, body_a, date_a = rows[obs_a_id]
        _, title_b, body_b, date_b = rows[obs_b_id]

        model = config.get("contradictions", {}).get(
            "classification_model", "claude-haiku-4-5-20251001"
        )

        prompt = (
            'You are analysing two observations about the same person from a memory system.\n'
            'Classify their relationship.\n\n'
            f'Observation A (created {date_a}): "{body_a}"\n'
            f'Observation B (created {date_b}): "{body_b}"\n\n'
            'Classify as exactly one of:\n'
            '- supporting: A reinforces or is consistent with B\n'
            '- neutral: A and B are about unrelated topics despite textual similarity\n'
            '- contradicting: A and B make incompatible claims about the same thing\n'
            '- superseding: The newer observation is a factual update that replaces the older\n'
            '- evolving: A genuine change over time \u2014 both were correct in their era\n\n'
            'Respond with ONLY this JSON (no markdown, no explanation outside the JSON):\n'
            '{"relationship": "...", "confidence": 0.0-1.0, "reasoning": "one sentence"}'
        )

        api_key = _get_anthropic_api_key(config)

        # pgai call -- SET LOCAL requires being in a transaction
        # psycopg2 defaults to autocommit=False, so we are in an implicit transaction
        cur.execute("SET LOCAL ai.anthropic_api_key = %s", (api_key,))
        cur.execute("""
            SELECT ai.anthropic_generate(
                %s,
                jsonb_build_array(
                    jsonb_build_object('role', 'user', 'content', %s)
                ),
                max_tokens => 200,
                temperature => 0.0
            ) -> 'content' -> 0 ->> 'text' AS response
        """, (model, prompt))

        response_row = cur.fetchone()
        if not response_row or not response_row[0]:
            return None

        parsed = _parse_llm_json(response_row[0])

        return {
            "observation_a": obs_a_id,
            "observation_b": obs_b_id,
            "relationship": parsed["relationship"],
            "confidence": float(parsed["confidence"]),
            "reasoning": parsed["reasoning"],
            "model_used": model,
        }
    finally:
        cur.close()
        conn.close()


def _store_contradiction(config: dict, obs_a: int, obs_b: int, result: dict) -> int:
    """Store a classified pair in memory.contradictions.

    Returns the contradiction ID.
    """
    conn = get_connection(config)
    cur = conn.cursor()

    try:
        cur.execute("""
            INSERT INTO memory.contradictions
                (observation_a, observation_b, relationship, confidence, reasoning, model_used)
            VALUES (%s, %s, %s, %s, %s, %s)
            ON CONFLICT (observation_a, observation_b) DO UPDATE SET
                relationship = EXCLUDED.relationship,
                confidence = EXCLUDED.confidence,
                reasoning = EXCLUDED.reasoning,
                model_used = EXCLUDED.model_used,
                detected_at = now()
            RETURNING id
        """, (obs_a, obs_b, result["relationship"], result["confidence"],
              result["reasoning"], result["model_used"]))
        row = cur.fetchone()
        conn.commit()
        return row[0]
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()


def detect_for_observation(config: dict, observation_id: int) -> dict:
    """Full detection pipeline for a single observation.

    Ensures embedding exists, finds candidates, classifies each pair,
    stores results. Returns summary.
    """
    # Ensure observation is embedded
    embed_observation(config, observation_id)

    # Find candidates
    candidates = find_candidates(config, observation_id)

    classified = 0
    skipped = 0
    pairs = []

    for candidate in candidates:
        cand_id = candidate["observation_id"]

        # Canonical pair ordering (observation_a < observation_b)
        obs_a = min(observation_id, cand_id)
        obs_b = max(observation_id, cand_id)

        # Skip if already classified
        conn = get_connection(config)
        cur = conn.cursor()
        try:
            cur.execute("""
                SELECT id FROM memory.contradictions
                WHERE observation_a = %s AND observation_b = %s
            """, (obs_a, obs_b))
            exists = cur.fetchone()
        finally:
            cur.close()
            conn.close()

        if exists:
            continue

        # Classify the pair (skip on transient API errors)
        try:
            result = classify_pair(config, obs_a, obs_b)
        except Exception:
            skipped += 1
            continue
        if result:
            _store_contradiction(config, obs_a, obs_b, result)
            classified += 1
            pairs.append(result)

    return {
        "observation_id": observation_id,
        "candidates_found": len(candidates),
        "classified": classified,
        "skipped": skipped,
        "pairs": pairs,
    }


def batch_detect(config, limit=0):
    """Detect contradictions across unexamined observation pairs.
    Embeds unembedded observations first, then runs detection for
    observations not yet appearing in any contradiction pair."""
    if limit <= 0:
        limit = config["contradictions"]["max_batch_size"]

    # Embed unembedded observations
    batch_embed_observations(config, limit=limit * 2)

    # Find observations not yet checked
    conn = get_connection(config)
    cur = conn.cursor()
    try:
        cur.execute("""
            SELECT o.id FROM identity.observations o
            JOIN identity.observation_embeddings oe ON oe.observation_id = o.id
            WHERE o.status = 'active'
              AND NOT EXISTS (
                  SELECT 1 FROM memory.contradictions c
                  WHERE c.observation_a = o.id OR c.observation_b = o.id
              )
            ORDER BY o.id
            LIMIT %s
        """, (limit,))
        ids = [row[0] for row in cur.fetchall()]
    finally:
        cur.close()
        conn.close()

    total_pairs = 0
    for obs_id in ids:
        result = detect_for_observation(config, obs_id)
        total_pairs += result["classified"]

    return {"processed": len(ids), "total_pairs": total_pairs}


def get_unresolved(config, limit=20):
    """Fetch unresolved contradictions with full observation details.
    Ordered by severity: contradicting first, then evolving, then superseding."""
    conn = get_connection(config)
    cur = conn.cursor()
    try:
        cur.execute("""
            SELECT
                c.id, c.observation_a, c.observation_b,
                c.relationship, c.confidence, c.reasoning,
                c.status, c.detected_at,
                oa.title AS title_a, oa.body AS body_a,
                ob.title AS title_b, ob.body AS body_b
            FROM memory.contradictions c
            JOIN identity.observations oa ON oa.id = c.observation_a
            JOIN identity.observations ob ON ob.id = c.observation_b
            WHERE c.status = 'unresolved'
            ORDER BY
                CASE c.relationship
                    WHEN 'contradicting' THEN 1
                    WHEN 'evolving' THEN 2
                    WHEN 'superseding' THEN 3
                    ELSE 4
                END,
                c.confidence DESC
            LIMIT %s
        """, (limit,))
        return [
            {
                "id": row[0],
                "observation_a": {"id": row[1], "title": row[8], "body": row[9]},
                "observation_b": {"id": row[2], "title": row[10], "body": row[11]},
                "relationship": row[3],
                "confidence": float(row[4]),
                "reasoning": row[5],
                "status": row[6],
                "detected_at": str(row[7]),
            }
            for row in cur.fetchall()
        ]
    finally:
        cur.close()
        conn.close()


def auto_resolve(config):
    """Auto-resolve contradictions: dismiss supporting/neutral, resolve superseding."""
    threshold = config["contradictions"]["auto_resolve_confidence"]
    conn = get_connection(config)
    cur = conn.cursor()
    try:
        # Dismiss supporting and neutral
        cur.execute("""
            UPDATE memory.contradictions
            SET status = 'dismissed', resolved_at = NOW(),
                resolution = 'Auto-dismissed: relationship is ' || relationship
            WHERE status = 'unresolved'
              AND relationship IN ('supporting', 'neutral')
            RETURNING id
        """)
        dismissed = len(cur.fetchall())

        # Resolve high-confidence superseding
        cur.execute("""
            SELECT id, observation_a, observation_b, confidence
            FROM memory.contradictions
            WHERE status = 'unresolved'
              AND relationship = 'superseding'
              AND confidence >= %s
        """, (threshold,))
        superseding_rows = cur.fetchall()

        resolved = 0
        for row in superseding_rows:
            c_id, obs_a, obs_b = row[0], row[1], row[2]
            cur.execute("""
                SELECT id, created_at FROM identity.observations
                WHERE id IN (%s, %s) ORDER BY created_at DESC
            """, (obs_a, obs_b))
            obs_rows = cur.fetchall()
            if len(obs_rows) == 2:
                newer_id = obs_rows[0][0]
                older_id = obs_rows[1][0]
                cur.execute("""
                    UPDATE identity.observations
                    SET status = 'superseded', superseded_by = %s
                    WHERE id = %s AND status = 'active'
                """, (newer_id, older_id))
                cur.execute("""
                    UPDATE memory.contradictions
                    SET status = 'resolved', resolved_at = NOW(),
                        resolution = 'Auto-resolved: observation ' || %s || ' superseded by ' || %s
                    WHERE id = %s
                """, (str(older_id), str(newer_id), c_id))
                resolved += 1

        conn.commit()
        return {"dismissed": dismissed, "resolved": resolved}
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()


def resolve_contradiction(config, contradiction_id, resolution):
    """Manually resolve a contradiction with a resolution note."""
    conn = get_connection(config)
    cur = conn.cursor()
    try:
        cur.execute("""
            UPDATE memory.contradictions
            SET status = 'resolved', resolved_at = NOW(), resolution = %s
            WHERE id = %s
            RETURNING id, status, resolution
        """, (resolution, contradiction_id))
        row = cur.fetchone()
        conn.commit()
        if not row:
            raise ValueError(f"Contradiction {contradiction_id} not found")
        return {"id": row[0], "status": row[1], "resolution": row[2]}
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
        conn.close()
