"""Relationship memory manager — versioned updates, temporal queries, calibration."""

from core.db import get_connection


def relationship_summary(
    config: dict,
    person_id: int,
    max_tier: int = 1,
) -> dict:
    """Current relationship state organised by dimension.

    Returns dimensions with active relationships, ordered by confidence.
    'versions' count indicates depth of superseded chain history.
    """
    conn = get_connection(config)
    cur = None

    try:
        cur = conn.cursor()

        cur.execute("""
            SELECT r.id, r.dimension, r.title, r.confidence,
                   r.first_observed, r.last_reinforced
            FROM identity.relationships r
            WHERE r.person_id = %s
              AND r.status = 'active'
              AND r.privacy_tier <= %s
            ORDER BY r.dimension, r.confidence DESC
        """, (person_id, max_tier))

        dimensions: dict = {}
        ids = []
        for row in cur.fetchall():
            rid, dim, title, conf, first_obs, last_reinf = row
            ids.append(rid)
            entry = {
                "id": rid,
                "title": title,
                "confidence": float(conf) if conf else 0.5,
                "first_observed": first_obs.isoformat() if first_obs else None,
                "last_reinforced": last_reinf.isoformat() if last_reinf else None,
                "versions": 1,
            }
            dimensions.setdefault(dim, []).append(entry)

        # Count superseded versions for each active relationship
        if ids:
            cur.execute("""
                WITH RECURSIVE chain AS (
                    SELECT r.id, r.superseded_by AS active_id
                    FROM identity.relationships r
                    WHERE r.superseded_by = ANY(%s)
                    UNION ALL
                    SELECT r2.id, c.active_id
                    FROM identity.relationships r2
                    JOIN chain c ON r2.superseded_by = c.id
                )
                SELECT active_id, COUNT(*) + 1 AS versions
                FROM chain
                GROUP BY active_id
            """, (ids,))

            version_counts = {row[0]: row[1] for row in cur.fetchall()}
            for entries in dimensions.values():
                for entry in entries:
                    if entry["id"] in version_counts:
                        entry["versions"] = version_counts[entry["id"]]

        total_active = sum(len(v) for v in dimensions.values())
        cur.execute("""
            SELECT COUNT(*) FROM identity.relationships
            WHERE person_id = %s AND status = 'superseded'
        """, (person_id,))
        total_superseded = cur.fetchone()[0]

        return {
            "person_id": person_id,
            "dimensions": dimensions,
            "total_active": total_active,
            "total_superseded": total_superseded,
        }

    except Exception:
        conn.rollback()
        raise

    finally:
        if cur is not None:
            cur.close()
        conn.close()


def relationship_timeline(
    config: dict,
    person_id: int,
    dimension: str | None = None,
    include_evidence: bool = False,
) -> list[dict]:
    """Walk superseded chains to show relationship evolution over time.

    Returns a chronologically ordered list of relationship states for
    person_id. If dimension is given, filters to that dimension only.
    For active relationships with no superseded history, returns a
    single-entry list per relationship. For evolved relationships, returns
    the full chain oldest-first.

    Each entry:
        id, dimension, title, body, confidence, status,
        first_observed, last_reinforced, superseded_by,
        evidence (list | None — only if include_evidence=True)
    """
    conn = get_connection(config)
    cur = None

    try:
        cur = conn.cursor()

        dimension_filter = "AND r.dimension = %(dimension)s" if dimension is not None else ""

        query = f"""
            WITH RECURSIVE chain AS (
                -- Anchor: active relationships for this person
                SELECT r.id, r.dimension, r.title, r.body, r.confidence, r.status,
                       r.first_observed, r.last_reinforced, r.superseded_by,
                       r.id AS root_id
                FROM identity.relationships r
                WHERE r.person_id = %(person_id)s
                  AND r.status = 'active'
                  {dimension_filter}
                UNION ALL
                -- Recursive: predecessors (rows whose superseded_by = current chain member)
                SELECT r2.id, r2.dimension, r2.title, r2.body, r2.confidence, r2.status,
                       r2.first_observed, r2.last_reinforced, r2.superseded_by,
                       c.root_id
                FROM identity.relationships r2
                JOIN chain c ON r2.superseded_by = c.id
            )
            SELECT id, dimension, title, body, confidence, status,
                   first_observed, last_reinforced, superseded_by, root_id
            FROM chain
            ORDER BY root_id, first_observed ASC NULLS LAST
        """

        params = {"person_id": person_id, "dimension": dimension}
        cur.execute(query, params)

        rows = cur.fetchall()
        if not rows:
            return []

        entries = []
        ids_seen = []
        for row in rows:
            rid, dim, title, body, conf, status, first_obs, last_reinf, sup_by, root_id = row
            entry = {
                "id": rid,
                "dimension": dim,
                "title": title,
                "body": body,
                "confidence": float(conf) if conf is not None else 0.5,
                "status": status,
                "first_observed": first_obs.isoformat() if first_obs else None,
                "last_reinforced": last_reinf.isoformat() if last_reinf else None,
                "superseded_by": sup_by,
                "evidence": None,
            }
            entries.append(entry)
            ids_seen.append(rid)

        if include_evidence and ids_seen:
            cur.execute("""
                SELECT re.relationship_id, s.segment_text AS segment_body, s.id AS segment_id
                FROM identity.relationship_evidence re
                JOIN memory.segments s ON re.segment_id = s.id
                WHERE re.relationship_id = ANY(%(ids)s)
                ORDER BY re.relationship_id, s.id
            """, {"ids": ids_seen})

            evidence_map: dict = {}
            for ev_row in cur.fetchall():
                rel_id, seg_body, seg_id = ev_row
                evidence_map.setdefault(rel_id, []).append({
                    "segment_id": seg_id,
                    "body": seg_body,
                })

            for entry in entries:
                entry["evidence"] = evidence_map.get(entry["id"], [])

        return entries

    except Exception:
        conn.rollback()
        raise

    finally:
        if cur is not None:
            cur.close()
        conn.close()


def update_relationship(
    config: dict,
    relationship_id: int,
    new_body: str,
    new_confidence: float,
    evidence_segments: list,
    reason: str,
) -> dict:
    """Versioned update. Preserves the old version in the superseded chain.

    Steps:
    1. Validate relationship_id exists and status='active'. Raise ValueError if not.
    2. Inherit first_observed from the current active row (already set correctly
       from prior updates in the chain).
    3. Insert new relationship row inheriting metadata from the old row.
    4. Update old row: status='superseded', superseded_by=new_row.id
    5. Link evidence_segments to new relationship via identity.relationship_evidence.
    6. Return {new_id, superseded_id, chain_depth, dimension, reason}.
    """
    conn = get_connection(config)
    cur = None

    try:
        cur = conn.cursor()

        # Step 1: Validate relationship exists and is active
        cur.execute(
            """SELECT id, person_id, dimension, title, privacy_tier, first_observed
               FROM identity.relationships
               WHERE id = %s AND status = 'active'""",
            (relationship_id,)
        )
        row = cur.fetchone()
        if row is None:
            raise ValueError(
                f"Relationship {relationship_id} does not exist or is not active"
            )
        old_id, person_id, dimension, title, privacy_tier, first_observed = row

        # Step 2: Count chain depth (backward walk from old active row through predecessors)
        cur.execute(
            """WITH RECURSIVE chain AS (
                   SELECT id FROM identity.relationships WHERE id = %s
                   UNION ALL
                   SELECT r.id FROM identity.relationships r
                   JOIN chain c ON r.superseded_by = c.id
               )
               SELECT COUNT(*) FROM chain""",
            (old_id,)
        )
        existing_depth = cur.fetchone()[0]

        # Step 3: Insert new relationship row
        cur.execute(
            """INSERT INTO identity.relationships
               (person_id, dimension, title, body, confidence, status,
                first_observed, last_reinforced, superseded_by, privacy_tier)
               VALUES (%s, %s, %s, %s, %s, 'active',
                       %s, NOW(), NULL, %s)
               RETURNING id""",
            (person_id, dimension, title, new_body, new_confidence,
             first_observed, privacy_tier)
        )
        new_id = cur.fetchone()[0]

        # Step 4: Mark old row as superseded
        cur.execute(
            """UPDATE identity.relationships
               SET status = 'superseded', superseded_by = %s
               WHERE id = %s""",
            (new_id, old_id)
        )

        # Step 5: Link evidence segments to new relationship
        for seg_id in evidence_segments:
            cur.execute(
                """INSERT INTO identity.relationship_evidence
                   (relationship_id, segment_id)
                   VALUES (%s, %s)""",
                (new_id, seg_id)
            )

        conn.commit()

        return {
            "new_id": new_id,
            "superseded_id": old_id,
            "chain_depth": existing_depth + 1,
            "dimension": dimension,
            "reason": reason,
        }

    except ValueError:
        conn.rollback()
        raise

    except Exception:
        conn.rollback()
        raise

    finally:
        if cur is not None:
            cur.close()
        conn.close()


def _backfill_timestamps(
    config: dict,
    dry_run: bool = True,
) -> dict:
    """
    Backfill first_observed and last_reinforced on active relationships
    from evidence segment dates.

    Phase 3 of calibrate_relationships(). Pure SQL, no model calls.

    first_observed = earliest segment created_at across full superseded chain.
    last_reinforced = latest segment created_at for the active relationship only.

    Only updates relationships that have at least one evidence segment.
    Relationships with no evidence are left unchanged.

    Returns:
        {
            "updated": int,              # rows actually updated (0 in dry_run)
            "skipped_no_evidence": int,  # active rels with no evidence
            "dry_run": bool
        }
    """
    conn = get_connection(config)
    cur = None

    # WITH RECURSIVE CTE: threads active root ID down through all predecessors,
    # then joins to relationship_evidence → memory.segments to get dates.
    evidence_dates_cte = """
        WITH RECURSIVE chain AS (
            SELECT id, superseded_by, id AS active_root
            FROM identity.relationships
            WHERE status = 'active'
            UNION ALL
            SELECT r.id, r.superseded_by, c.active_root
            FROM identity.relationships r
            JOIN chain c ON r.superseded_by = c.id
        ),
        evidence_dates AS (
            SELECT
                c.active_root,
                MIN(s.created_at) AS earliest,
                MAX(CASE WHEN re.relationship_id = c.active_root
                         THEN s.created_at END) AS latest_active
            FROM chain c
            JOIN identity.relationship_evidence re ON re.relationship_id = c.id
            JOIN memory.segments s ON s.id = re.segment_id
            GROUP BY c.active_root
            HAVING COUNT(re.segment_id) > 0
        )
    """

    try:
        cur = conn.cursor()

        # Count how many active relationships would be updated
        cur.execute(evidence_dates_cte + """
            SELECT COUNT(*) FROM evidence_dates
        """)
        would_update = cur.fetchone()[0]

        # Count active relationships with no evidence (skipped)
        cur.execute(evidence_dates_cte + """
            SELECT COUNT(*)
            FROM identity.relationships r
            WHERE r.status = 'active'
              AND r.id NOT IN (SELECT active_root FROM evidence_dates)
        """)
        skipped_no_evidence = cur.fetchone()[0]

        if dry_run:
            return {
                "updated": would_update,
                "skipped_no_evidence": skipped_no_evidence,
                "dry_run": True,
            }

        # Live run: perform the UPDATE
        cur.execute(evidence_dates_cte + """
            UPDATE identity.relationships r
            SET
                first_observed = ed.earliest,
                last_reinforced = ed.latest_active
            FROM evidence_dates ed
            WHERE r.id = ed.active_root
              AND r.status = 'active'
        """)
        updated = cur.rowcount
        conn.commit()

        return {
            "updated": updated,
            "skipped_no_evidence": skipped_no_evidence,
            "dry_run": False,
        }

    except Exception:
        conn.rollback()
        raise

    finally:
        if cur is not None:
            cur.close()
        conn.close()




def calibrate_relationships(
    config: dict,
    dry_run: bool = True,
) -> dict:
    """Three-phase batch calibration of the relationships table.

    Phase 1 — Deduplicate:
        Within each dimension, identify relationships describing the same
        dynamic. Use Opus to classify pairs as duplicate/distinct. Keep
        the richest version, supersede the rest (first real use of the
        versioning chain).

    Phase 2 — Calibrate confidence:
        Score surviving relationships based on:
        - Evidence depth (number of supporting segments)
        - Evidence breadth (distinct conversations, not just one batch)
        - How foundational vs incidental the dynamic is
        - Specificity (precise/actionable vs vague/general)

        Uses Opus for judgment.

    Phase 3 — Backfill timestamps:
        Call _backfill_timestamps(config, dry_run=dry_run)
        Pure SQL, no model needed.

    Returns: {
        duplicates_found: int,
        duplicates_superseded: int,
        confidence_updated: int,
        timestamps_backfilled: int,
        dimension_summary: {dimension: {active: int, superseded: int}},
        dry_run: bool
    }
    """
    import re as _re

    from core.contradictions import _get_anthropic_api_key

    api_key = _get_anthropic_api_key(config)
    dedup_model = config.get("relationships", {}).get(
        "calibration_model", "claude-opus-4-6"
    )
    scoring_model = config.get("relationships", {}).get(
        "scoring_model", "claude-haiku-4-5-20251001"
    )

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _pg_generate(cur, prompt: str, max_tokens: int = 1024, model: str = None) -> str:
        """Call ai.anthropic_generate via pgai and return text."""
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
        """
        Parse Opus dedup response into list of (pair_index, is_duplicate, keep_which).
        keep_which is 'A' or 'B' (which to keep), or None if DISTINCT.
        """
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
        """Parse Opus scoring response. Returns list of (rel_index, score)."""
        results = []
        for i in range(count):
            pattern = rf"REL_{i+1}:\s*([\d.]+)"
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
    # Phase 1 — Deduplication
    # ------------------------------------------------------------------

    duplicates_found = 0
    duplicates_superseded = 0
    dimension_summary: dict = {}
    superseded_this_run: set = set()

    conn = get_connection(config)
    cur = None

    try:
        cur = conn.cursor()

        # Fetch all active relationships grouped by dimension
        cur.execute("""
            SELECT id, dimension, title, body, confidence
            FROM identity.relationships
            WHERE status = 'active'
            ORDER BY dimension, confidence DESC
        """)
        all_rels = cur.fetchall()

        by_dim: dict = {}
        for row in all_rels:
            rid, dim, title, body, conf = row
            by_dim.setdefault(dim, []).append({
                "id": rid,
                "title": title or "",
                "body": body or "",
                "confidence": float(conf) if conf else 0.5,
            })

        for dim, rels in by_dim.items():
            dim_active = len(rels)
            dim_superseded = 0

            if len(rels) <= 1:
                dimension_summary[dim] = {"active": dim_active, "superseded": 0}
                continue

            # Find candidate duplicate pairs via trigram similarity (threshold 0.5)
            # Capped at 20 pairs per dimension to keep API calls bounded
            ids = [r["id"] for r in rels]
            cur.execute("""
                SELECT a.id AS id_a, b.id AS id_b
                FROM identity.relationships a
                JOIN identity.relationships b ON b.id > a.id
                WHERE a.id = ANY(%s) AND b.id = ANY(%s)
                  AND similarity(a.title, b.title) > 0.5
                ORDER BY similarity(a.title, b.title) DESC
                LIMIT 20
            """, (ids, ids))
            sim_rows = cur.fetchall()

            if not sim_rows:
                dimension_summary[dim] = {"active": dim_active, "superseded": 0}
                continue

            id_to_rel = {r["id"]: r for r in rels}
            all_pairs = [
                (id_to_rel[row[0]], id_to_rel[row[1]])
                for row in sim_rows
                if row[0] in id_to_rel and row[1] in id_to_rel
            ]

            # Batch up to 10 pairs per Opus call
            BATCH = 10
            for batch_start in range(0, len(all_pairs), BATCH):
                batch = [
                    (a, b) for a, b in all_pairs[batch_start:batch_start + BATCH]
                    if a["id"] not in superseded_this_run and b["id"] not in superseded_this_run
                ]
                if not batch:
                    continue

                pair_lines = []
                for idx, (a, b) in enumerate(batch):
                    pair_lines.append(
                        f"PAIR_{idx+1}:\n"
                        f"  A (id={a['id']}): {a['title']}\n"
                        f"     {a['body'][:200]}\n"
                        f"  B (id={b['id']}): {b['title']}\n"
                        f"     {b['body'][:200]}"
                    )
                formatted_pairs = "\n\n".join(pair_lines)

                dedup_prompt = (
                    f"You are reviewing relationships extracted from conversations between "
                    f"Claude and John to identify duplicates.\n\n"
                    f"Dimension: {dim}\n\n"
                    f"Review these pairs and classify each as DUPLICATE or DISTINCT:\n\n"
                    f"{formatted_pairs}\n\n"
                    f"For each pair, respond with:\n"
                    f"PAIR_N: DUPLICATE [keep: A|B] [reason: one sentence]\n"
                    f"or\n"
                    f"PAIR_N: DISTINCT [reason: one sentence]\n\n"
                    f"Where A is the first relationship and B is the second. "
                    f"\"Keep\" means which version is richer/more informative — "
                    f"the other will be superseded."
                )

                raw = _pg_generate(cur, dedup_prompt, max_tokens=800)
                parsed = _parse_dedup_response(raw, len(batch))

                for pair_idx, is_dup, keep in parsed:
                    if not is_dup:
                        continue
                    a, b = batch[pair_idx]
                    to_supersede = b if keep == "A" else a
                    to_keep_rel = a if keep == "A" else b

                    duplicates_found += 1

                    if to_supersede["id"] not in superseded_this_run:
                        if not dry_run:
                            update_relationship(
                                config,
                                to_supersede["id"],
                                new_body=to_keep_rel["body"],
                                new_confidence=to_keep_rel["confidence"],
                                evidence_segments=[],
                                reason=(
                                    f"Deduplication: merged with id={to_keep_rel['id']} "
                                    f"(richer version kept)"
                                ),
                            )
                        superseded_this_run.add(to_supersede["id"])
                        duplicates_superseded += 1
                        dim_superseded += 1

            dimension_summary[dim] = {
                "active": dim_active - dim_superseded,
                "superseded": dim_superseded,
            }

        conn.commit()

    except Exception:
        conn.rollback()
        raise
    finally:
        if cur is not None:
            cur.close()
        conn.close()

    # ------------------------------------------------------------------
    # Phase 2 — Confidence scoring
    # ------------------------------------------------------------------

    confidence_updated = 0

    conn2 = get_connection(config)
    cur2 = None

    try:
        cur2 = conn2.cursor()

        # Exclude any relationships superseded in phase 1
        exclude_ids = tuple(superseded_this_run) if superseded_this_run else (-1,)

        cur2.execute("""
            SELECT
                r.id,
                r.dimension,
                r.title,
                r.body,
                r.confidence,
                COUNT(DISTINCT re.segment_id) AS evidence_count,
                COUNT(DISTINCT s.conversation_id) AS distinct_convs
            FROM identity.relationships r
            LEFT JOIN identity.relationship_evidence re ON re.relationship_id = r.id
            LEFT JOIN memory.segments s ON s.id = re.segment_id
            WHERE r.status = 'active'
              AND r.id != ALL(%s)
            GROUP BY r.id, r.dimension, r.title, r.body, r.confidence
            ORDER BY r.dimension, r.id
        """, (list(exclude_ids),))

        surviving = cur2.fetchall()

        # Batch up to 30 relationships per Opus call
        SCORE_BATCH = 30
        for batch_start in range(0, len(surviving), SCORE_BATCH):
            batch = surviving[batch_start:batch_start + SCORE_BATCH]

            rel_lines = []
            for idx, row in enumerate(batch):
                rid, dim, title, body, conf, ev_count, dist_convs = row
                rel_lines.append(
                    f"REL_{idx+1} (id={rid}, dimension={dim}):\n"
                    f"  Title: {title}\n"
                    f"  Body: {(body or '')[:300]}\n"
                    f"  Evidence count: {ev_count}, Distinct conversations: {dist_convs}"
                )
            formatted_rels = "\n\n".join(rel_lines)

            ev_summary = ", ".join(
                f"REL_{idx+1}: {row[5]} segs/{row[6]} convs"
                for idx, row in enumerate(batch)
            )

            scoring_prompt = (
                f"Score these relationships for confidence (0.0-1.0).\n\n"
                f"Factors (weights):\n"
                f"- Evidence count (30%): more segments = more reinforcement\n"
                f"- Evidence breadth (25%): distinct conversations vs one batch\n"
                f"- Foundational weight (25%): core dynamic or incidental observation?\n"
                f"- Specificity (20%): precise/actionable or vague/general?\n\n"
                f"Evidence stats: {ev_summary}\n\n"
                f"For each relationship respond exactly:\n"
                f"REL_N: <score 0.0-1.0> [reason: brief]\n\n"
                f"Relationships:\n{formatted_rels}"
            )

            raw = _pg_generate(cur2, scoring_prompt, max_tokens=1200, model=scoring_model)
            parsed_scores = _parse_scoring_response(raw, len(batch))

            for idx, score in parsed_scores:
                if score is None:
                    continue
                row = batch[idx]
                rid = row[0]
                old_conf = float(row[4]) if row[4] else 0.5
                if abs(score - old_conf) < 0.01:
                    continue
                if not dry_run:
                    cur2.execute(
                        "UPDATE identity.relationships SET confidence = %s WHERE id = %s",
                        (score, rid)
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
    # Phase 3 — Backfill timestamps
    # ------------------------------------------------------------------

    backfill_result = _backfill_timestamps(config, dry_run=dry_run)
    timestamps_backfilled = backfill_result["updated"]

    return {
        "duplicates_found": duplicates_found,
        "duplicates_superseded": duplicates_superseded,
        "confidence_updated": confidence_updated,
        "timestamps_backfilled": timestamps_backfilled,
        "dimension_summary": dimension_summary,
        "dry_run": dry_run,
    }
