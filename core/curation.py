"""Opus curation — reviewing and refining the EI's perceptions."""
from core.db import get_connection


def calibrate_confidence(config: dict) -> dict:
    """Preview confidence adjustments based on evidence count and reinforcement.

    Observations with more evidence segments and more recent reinforcement
    get higher confidence. This is a heuristic baseline — genuine curation
    requires judgment, but this gets us past uniform 0.5.

    Formula:
        base = 0.4
        + 0.1 * min(evidence_count, 5) / 5   (up to +0.1 for evidence)
        + 0.1 if reinforced in last 90 days    (recency bonus)
        + 0.1 if evidence_count >= 3           (well-supported bonus)
        capped at 0.9 (1.0 reserved for manually verified)
    """
    conn = get_connection(config)
    cur = conn.cursor()

    try:
        cur.execute("""
            WITH evidence_counts AS (
                SELECT
                    o.id,
                    o.title,
                    o.confidence AS old_confidence,
                    COUNT(oe.id) AS evidence_count,
                    o.last_reinforced
                FROM identity.observations o
                LEFT JOIN identity.observation_evidence oe ON oe.observation_id = o.id
                WHERE o.status = 'active'
                GROUP BY o.id, o.title, o.confidence, o.last_reinforced
            )
            SELECT
                id,
                title,
                old_confidence,
                evidence_count,
                last_reinforced,
                LEAST(0.9,
                    0.4
                    + 0.1 * LEAST(evidence_count, 5)::float / 5.0
                    + CASE WHEN last_reinforced >= CURRENT_DATE - INTERVAL '90 days' THEN 0.1 ELSE 0.0 END
                    + CASE WHEN evidence_count >= 3 THEN 0.1 ELSE 0.0 END
                ) AS new_confidence
            FROM evidence_counts
            ORDER BY evidence_count DESC
        """)

        rows = cur.fetchall()
        total = len(rows)
        updates = []
        for row in rows:
            old = float(row[2]) if row[2] else 0.5
            new = round(float(row[5]), 2)
            if abs(old - new) > 0.01:
                updates.append({
                    "id": row[0],
                    "title": row[1],
                    "old_confidence": old,
                    "new_confidence": new,
                    "evidence_count": row[3],
                })

        return {
            "total_active_observations": total,
            "updates_needed": len(updates),
            "preview": updates[:20],
        }

    finally:
        cur.close()
        conn.close()


def apply_confidence_calibration(config: dict) -> dict:
    """Apply the confidence calibration to all active observations."""
    conn = get_connection(config)
    cur = conn.cursor()

    try:
        cur.execute("""
            WITH evidence_counts AS (
                SELECT
                    o.id,
                    COUNT(oe.id) AS evidence_count,
                    o.last_reinforced
                FROM identity.observations o
                LEFT JOIN identity.observation_evidence oe ON oe.observation_id = o.id
                WHERE o.status = 'active'
                GROUP BY o.id, o.last_reinforced
            )
            UPDATE identity.observations o
            SET confidence = LEAST(0.9,
                0.4
                + 0.1 * LEAST(ec.evidence_count, 5)::float / 5.0
                + CASE WHEN ec.last_reinforced >= CURRENT_DATE - INTERVAL '90 days' THEN 0.1 ELSE 0.0 END
                + CASE WHEN ec.evidence_count >= 3 THEN 0.1 ELSE 0.0 END
            )
            FROM evidence_counts ec
            WHERE ec.id = o.id
              AND o.status = 'active'
        """)

        updated = cur.rowcount
        conn.commit()

        return {"calibrated": updated}

    except Exception:
        conn.rollback()
        raise

    finally:
        cur.close()
        conn.close()


def find_duplicates(config: dict, similarity_threshold: float = 0.8) -> list[dict]:
    """Find observations with very similar titles that may be duplicates.

    Uses trigram similarity (pg_trgm) if available, falls back to
    exact title matching.

    Args:
        config: Application config dict
        similarity_threshold: Title similarity threshold (0-1)
    """
    conn = get_connection(config)
    cur = conn.cursor()

    try:
        cur.execute("SELECT 1 FROM pg_extension WHERE extname = 'pg_trgm'")
        has_trgm = cur.fetchone() is not None

        if has_trgm:
            cur.execute("""
                SELECT
                    a.id AS id_a, a.title AS title_a, a.observation_type AS type_a,
                    b.id AS id_b, b.title AS title_b, b.observation_type AS type_b,
                    similarity(a.title, b.title) AS sim
                FROM identity.observations a
                JOIN identity.observations b ON a.id < b.id
                WHERE a.status = 'active' AND b.status = 'active'
                  AND a.person_id = b.person_id
                  AND similarity(a.title, b.title) >= %s
                ORDER BY sim DESC
                LIMIT 50
            """, (similarity_threshold,))
        else:
            cur.execute("""
                SELECT
                    a.id AS id_a, a.title AS title_a, a.observation_type AS type_a,
                    b.id AS id_b, b.title AS title_b, b.observation_type AS type_b,
                    1.0 AS sim
                FROM identity.observations a
                JOIN identity.observations b ON a.id < b.id
                WHERE a.status = 'active' AND b.status = 'active'
                  AND a.person_id = b.person_id
                  AND a.title = b.title
                ORDER BY a.title
                LIMIT 50
            """)

        pairs = []
        for row in cur.fetchall():
            pairs.append({
                "id_a": row[0], "title_a": row[1], "type_a": row[2],
                "id_b": row[3], "title_b": row[4], "type_b": row[5],
                "similarity": round(float(row[6]), 3),
            })

        return pairs

    finally:
        cur.close()
        conn.close()


def calibrate_observations(
    config: dict,
    dry_run: bool = True,
) -> dict:
    """Three-phase batch calibration of the observations table.

    Phase 1 — Semantic dedup:
        Within each domain, find observations with similar titles using
        trigram similarity (>0.4). Send candidate clusters to Opus for
        DUPLICATE/DISTINCT classification. Merge evidence from duplicates
        into the richest version, set superseded_by, mark as merged.

    Phase 2 — Confidence scoring:
        Use Haiku to score surviving observations based on evidence depth,
        evidence breadth (distinct conversations), foundational weight,
        and specificity.

    Phase 3 — Timestamp backfill:
        Set first_observed and last_reinforced from evidence links.

    Returns: {
        duplicates_found, duplicates_merged, confidence_updated,
        timestamps_backfilled, domain_summary, dry_run
    }
    """
    import re as _re

    from core.contradictions import _get_anthropic_api_key

    api_key = _get_anthropic_api_key(config)
    obs_config = config.get("observations", config.get("relationships", {}))
    dedup_model = obs_config.get("calibration_model", "claude-opus-4-6")
    scoring_model = obs_config.get("scoring_model", "claude-haiku-4-5-20251001")

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _pg_generate(cur, prompt: str, max_tokens: int = 1024, model: str = None) -> str:
        use_model = model or dedup_model
        cur.execute("SET LOCAL ai.anthropic_api_key = %s", (api_key,))
        cur.execute("""
            SELECT ai.anthropic_generate(
                %s,
                jsonb_build_array(
                    jsonb_build_object('role', 'user', 'content', %s)
                ),
                max_tokens => %s,
                temperature => 0.0
            ) -> 'content' -> 0 ->> 'text' AS response
        """, (use_model, prompt, max_tokens))
        row = cur.fetchone()
        return row[0] if row and row[0] else ""

    def _parse_dedup_response(raw: str, pair_count: int) -> list:
        results = []
        for i in range(pair_count):
            pattern = rf"PAIR_{i+1}:\s*(DUPLICATE|DISTINCT)"
            m = _re.search(pattern, raw, _re.IGNORECASE)
            if not m:
                results.append((i, False, None))
                continue
            verdict = m.group(1).upper()
            if verdict == "DISTINCT":
                results.append((i, False, None))
            else:
                keep_m = _re.search(
                    rf"PAIR_{i+1}:.*?keep:\s*([AB])", raw, _re.IGNORECASE | _re.DOTALL
                )
                keep = keep_m.group(1).upper() if keep_m else "A"
                results.append((i, True, keep))
        return results

    def _parse_scoring_response(raw: str, count: int) -> list:
        results = []
        for i in range(count):
            pattern = rf"OBS_{i+1}:\s*([\d.]+)"
            m = _re.search(pattern, raw, _re.IGNORECASE)
            if m:
                try:
                    score = min(1.0, max(0.0, float(m.group(1))))
                    results.append((i, score))
                except ValueError:
                    results.append((i, None))
            else:
                results.append((i, None))
        return results

    # ------------------------------------------------------------------
    # Phase 1 — Semantic deduplication
    # ------------------------------------------------------------------

    duplicates_found = 0
    duplicates_merged = 0
    domain_summary: dict = {}
    merged_this_run: set = set()

    conn = get_connection(config)
    cur = None

    try:
        cur = conn.cursor()

        # Fetch all active observations grouped by domain
        cur.execute("""
            SELECT id, domain, observation_type, title, body, confidence,
                   (SELECT count(*) FROM identity.observation_evidence
                    WHERE observation_id = o.id) AS evidence_count
            FROM identity.observations o
            WHERE status = 'active'
            ORDER BY domain, confidence DESC, id
        """)
        all_obs = cur.fetchall()

        by_domain: dict = {}
        for row in all_obs:
            oid, domain, otype, title, body, conf, ev = row
            domain = domain or "unknown"
            by_domain.setdefault(domain, []).append({
                "id": oid,
                "domain": domain,
                "type": otype or "",
                "title": title or "",
                "body": (body or "")[:200],
                "confidence": float(conf) if conf else 0.5,
                "evidence": ev,
            })

        for domain, obs_list in by_domain.items():
            dom_active = len(obs_list)
            dom_merged = 0

            if len(obs_list) <= 1:
                domain_summary[domain] = {"active": dom_active, "merged": 0}
                continue

            # Find candidate pairs via trigram similarity (>0.4 for wider net)
            ids = [o["id"] for o in obs_list]
            cur.execute("""
                SELECT a.id AS id_a, b.id AS id_b,
                       similarity(a.title, b.title) AS sim
                FROM identity.observations a
                JOIN identity.observations b ON b.id > a.id
                WHERE a.id = ANY(%s) AND b.id = ANY(%s)
                  AND a.status = 'active' AND b.status = 'active'
                  AND similarity(a.title, b.title) > 0.4
                ORDER BY sim DESC
                LIMIT 40
            """, (ids, ids))
            sim_rows = cur.fetchall()

            if not sim_rows:
                domain_summary[domain] = {"active": dom_active, "merged": 0}
                continue

            id_to_obs = {o["id"]: o for o in obs_list}
            all_pairs = [
                (id_to_obs[row[0]], id_to_obs[row[1]])
                for row in sim_rows
                if row[0] in id_to_obs and row[1] in id_to_obs
            ]

            # Batch up to 10 pairs per Opus call
            BATCH = 10
            for batch_start in range(0, len(all_pairs), BATCH):
                batch = [
                    (a, b) for a, b in all_pairs[batch_start:batch_start + BATCH]
                    if a["id"] not in merged_this_run and b["id"] not in merged_this_run
                ]
                if not batch:
                    continue

                pair_lines = []
                for idx, (a, b) in enumerate(batch):
                    pair_lines.append(
                        f"PAIR_{idx+1}:\n"
                        f"  A (id={a['id']}, type={a['type']}, evidence={a['evidence']}): "
                        f"{a['title']}\n"
                        f"     {a['body']}\n"
                        f"  B (id={b['id']}, type={b['type']}, evidence={b['evidence']}): "
                        f"{b['title']}\n"
                        f"     {b['body']}"
                    )
                formatted_pairs = "\n\n".join(pair_lines)

                dedup_prompt = (
                    f"You are reviewing observations about a person (John) extracted "
                    f"from conversations with Claude. Identify which pairs describe "
                    f"the SAME fact, trait, or pattern — even if worded differently.\n\n"
                    f"Domain: {domain}\n\n"
                    f"Two observations are DUPLICATE if they describe the same underlying "
                    f"fact or trait, even with different wording or level of detail. "
                    f"They are DISTINCT if they capture genuinely different information.\n\n"
                    f"Review these pairs:\n\n{formatted_pairs}\n\n"
                    f"For each pair respond:\n"
                    f"PAIR_N: DUPLICATE [keep: A|B] [reason: one sentence]\n"
                    f"or\n"
                    f"PAIR_N: DISTINCT [reason: one sentence]\n\n"
                    f"Keep the version that is richer, more specific, or has more evidence."
                )

                raw = _pg_generate(cur, dedup_prompt, max_tokens=800)
                parsed = _parse_dedup_response(raw, len(batch))

                for pair_idx, is_dup, keep in parsed:
                    if not is_dup:
                        continue
                    a, b = batch[pair_idx]
                    to_merge = b if keep == "A" else a
                    to_keep = a if keep == "A" else b

                    duplicates_found += 1

                    if to_merge["id"] not in merged_this_run:
                        if not dry_run:
                            # Reparent evidence
                            cur.execute("""
                                UPDATE identity.observation_evidence
                                SET observation_id = %s
                                WHERE observation_id = %s
                                AND NOT EXISTS (
                                    SELECT 1 FROM identity.observation_evidence ex
                                    WHERE ex.observation_id = %s
                                    AND ex.segment_id = identity.observation_evidence.segment_id
                                )
                            """, (to_keep["id"], to_merge["id"], to_keep["id"]))

                            # Mark as merged
                            cur.execute("""
                                UPDATE identity.observations
                                SET status = 'merged', superseded_by = %s
                                WHERE id = %s
                            """, (to_keep["id"], to_merge["id"]))

                        merged_this_run.add(to_merge["id"])
                        duplicates_merged += 1
                        dom_merged += 1

            domain_summary[domain] = {
                "active": dom_active - dom_merged,
                "merged": dom_merged,
            }

        if not dry_run:
            conn.commit()

    except Exception:
        conn.rollback()
        raise
    finally:
        if cur is not None:
            cur.close()
        conn.close()

    # ------------------------------------------------------------------
    # Phase 2 — Confidence scoring (Haiku)
    # ------------------------------------------------------------------

    confidence_updated = 0

    conn2 = get_connection(config)
    cur2 = None

    try:
        cur2 = conn2.cursor()

        exclude_ids = tuple(merged_this_run) if merged_this_run else (-1,)

        cur2.execute("""
            SELECT
                o.id, o.domain, o.observation_type, o.title, o.body,
                o.confidence,
                COUNT(DISTINCT oe.segment_id) AS evidence_count,
                COUNT(DISTINCT s.conversation_id) AS distinct_convs
            FROM identity.observations o
            LEFT JOIN identity.observation_evidence oe ON oe.observation_id = o.id
            LEFT JOIN memory.segments s ON s.id = oe.segment_id
            WHERE o.status = 'active'
              AND o.id != ALL(%s)
            GROUP BY o.id, o.domain, o.observation_type, o.title, o.body, o.confidence
            ORDER BY o.domain, o.id
        """, (list(exclude_ids),))

        surviving = cur2.fetchall()

        SCORE_BATCH = 30
        for batch_start in range(0, len(surviving), SCORE_BATCH):
            batch = surviving[batch_start:batch_start + SCORE_BATCH]

            obs_lines = []
            for idx, row in enumerate(batch):
                oid, domain, otype, title, body, conf, ev_count, dist_convs = row
                obs_lines.append(
                    f"OBS_{idx+1} (id={oid}, domain={domain}, type={otype}):\n"
                    f"  Title: {title}\n"
                    f"  Body: {(body or '')[:200]}\n"
                    f"  Evidence: {ev_count} segments across {dist_convs} conversations"
                )
            formatted_obs = "\n\n".join(obs_lines)

            scoring_prompt = (
                f"Score these observations about a person for confidence (0.0-1.0).\n\n"
                f"Factors:\n"
                f"- Evidence depth (30%): more supporting segments = higher\n"
                f"- Evidence breadth (25%): seen across distinct conversations, not one batch\n"
                f"- Foundational weight (25%): core trait/fact vs incidental detail\n"
                f"- Specificity (20%): precise/useful observation vs vague/generic\n\n"
                f"For each observation respond exactly:\n"
                f"OBS_N: <score 0.0-1.0> [reason: brief]\n\n"
                f"Observations:\n{formatted_obs}"
            )

            raw = _pg_generate(cur2, scoring_prompt, max_tokens=1500, model=scoring_model)
            parsed_scores = _parse_scoring_response(raw, len(batch))

            for idx, score in parsed_scores:
                if score is None:
                    continue
                row = batch[idx]
                oid = row[0]
                old_conf = float(row[5]) if row[5] else 0.5
                if abs(score - old_conf) < 0.01:
                    continue
                if not dry_run:
                    cur2.execute(
                        "UPDATE identity.observations SET confidence = %s WHERE id = %s",
                        (score, oid)
                    )
                confidence_updated += 1

        if not dry_run:
            conn2.commit()

    except Exception:
        conn2.rollback()
        raise
    finally:
        if cur2 is not None:
            cur2.close()
        conn2.close()

    # ------------------------------------------------------------------
    # Phase 3 — Timestamp backfill
    # ------------------------------------------------------------------

    timestamps_backfilled = 0

    conn3 = get_connection(config)
    cur3 = None

    try:
        cur3 = conn3.cursor()

        if not dry_run:
            cur3.execute("""
                WITH evidence_times AS (
                    SELECT
                        oe.observation_id,
                        MIN(s.created_at) AS earliest,
                        MAX(s.created_at) AS latest
                    FROM identity.observation_evidence oe
                    JOIN memory.segments s ON s.id = oe.segment_id
                    GROUP BY oe.observation_id
                )
                UPDATE identity.observations o
                SET first_observed = et.earliest,
                    last_reinforced = et.latest
                FROM evidence_times et
                WHERE et.observation_id = o.id
                  AND o.status = 'active'
                  AND (o.first_observed IS DISTINCT FROM et.earliest
                       OR o.last_reinforced IS DISTINCT FROM et.latest)
            """)
            timestamps_backfilled = cur3.rowcount
            conn3.commit()
        else:
            cur3.execute("""
                SELECT count(*)
                FROM identity.observation_evidence oe
                JOIN identity.observations o ON o.id = oe.observation_id
                WHERE o.status = 'active'
                  AND (o.first_observed IS NULL OR o.last_reinforced IS NULL)
            """)
            timestamps_backfilled = cur3.fetchone()[0]

    except Exception:
        conn3.rollback()
        raise
    finally:
        if cur3 is not None:
            cur3.close()
        conn3.close()

    return {
        "duplicates_found": duplicates_found,
        "duplicates_merged": duplicates_merged,
        "confidence_updated": confidence_updated,
        "timestamps_backfilled": timestamps_backfilled,
        "domain_summary": domain_summary,
        "dry_run": dry_run,
    }
