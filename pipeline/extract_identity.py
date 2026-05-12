#!/usr/bin/env python3
"""
Claude Memory — Identity Extraction Pipeline
==============================================
Extracts person knowledge and relationship observations from
memory.abstracts into the identity schema.

Phase 1: Historical extraction from existing abstracts (Opus).

Resumable: skips people/observations that already exist.

Usage:
    python3 extract_identity.py [--limit N] [--step person|observations|relationships|all]

Environment:
    DB_HOST, DB_PORT, DB_NAME, DB_USER — database connection
    POSTGRES_PASSWORD — database password
    ANTHROPIC_API_KEY — for Opus calls
    ENV_PATH — path to .env file (default: .env)
"""

import json
import os
import sys
import time
import argparse
from datetime import datetime

import psycopg2


# =============================================================================
# Configuration
# =============================================================================

DB_CONFIG = {
    "host": os.environ.get("DB_HOST", "127.0.0.1"),
    "port": int(os.environ.get("DB_PORT", 5432)),
    "dbname": os.environ.get("DB_NAME", "claude"),
    "user": os.environ.get("DB_USER", "postgres"),
}

OPUS_MODEL = "claude-opus-4-6"
MAX_TOKENS = 8192
BATCH_SIZE = 20
RELATIONSHIP_BATCH_SIZE = 30


def load_env():
    env_path = os.environ.get("ENV_PATH", ".env")
    env = {}
    try:
        with open(env_path) as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    key, _, val = line.partition("=")
                    env[key.strip()] = val.strip()
    except FileNotFoundError:
        pass
    for key in ("POSTGRES_PASSWORD", "ANTHROPIC_API_KEY"):
        if key in os.environ:
            env[key] = os.environ[key]
    return env

ENV = load_env()


def get_connection():
    config = dict(DB_CONFIG)
    if ENV.get("POSTGRES_PASSWORD"):
        config["password"] = ENV["POSTGRES_PASSWORD"]
    return psycopg2.connect(**config)


def get_anthropic():
    from anthropic import Anthropic
    api_key = ENV.get("ANTHROPIC_API_KEY")
    if not api_key:
        print("ERROR: ANTHROPIC_API_KEY not found")
        sys.exit(1)
    return Anthropic(api_key=api_key)


# =============================================================================
# Person creation
# =============================================================================

def create_people(conn, cur):
    """Create person records from archive conversation data."""
    cur.execute("""
        SELECT account_uuid,
               MIN(created_at) AS first_seen,
               MAX(created_at) AS last_seen
        FROM archive.conversations
        WHERE account_uuid IS NOT NULL AND account_uuid != ''
        GROUP BY account_uuid
    """)

    count = 0
    for account_uuid, first_seen, last_seen in cur.fetchall():
        cur.execute(
            "SELECT id FROM identity.people WHERE account_uuid = %s",
            (account_uuid,)
        )
        if cur.fetchone():
            cur.execute("""
                UPDATE identity.people SET last_seen = %s
                WHERE account_uuid = %s AND (last_seen IS NULL OR last_seen < %s)
            """, (last_seen, account_uuid, last_seen))
            continue

        cur.execute("""
            INSERT INTO identity.people (name, account_uuid, first_seen, last_seen)
            VALUES (%s, %s, %s, %s)
            RETURNING id
        """, ("John", account_uuid, first_seen, last_seen))
        pid = cur.fetchone()[0]
        count += 1
        print(f"  Created person: id={pid}, account={account_uuid[:12]}...")

    conn.commit()
    print(f"  People created/updated: {count}")


# =============================================================================
# Opus helper
# =============================================================================

def call_opus(client, system, prompt):
    """Call Opus with retry logic. Returns parsed JSON or None."""
    for attempt in range(3):
        try:
            response = client.messages.create(
                model=OPUS_MODEL,
                max_tokens=MAX_TOKENS,
                system=system,
                messages=[{"role": "user", "content": prompt}]
            )
            text = response.content[0].text.strip()
            if "```json" in text:
                text = text.split("```json")[1].split("```")[0].strip()
            elif "```" in text:
                text = text.split("```")[1].split("```")[0].strip()
            return json.loads(text)
        except json.JSONDecodeError as e:
            print(f"    JSON parse error: {e}")
            return None
        except Exception as e:
            if "rate_limit" in str(e) and attempt < 2:
                wait = 30 * (attempt + 1)
                print(f"    Rate limited, waiting {wait}s...")
                time.sleep(wait)
                continue
            print(f"    API error: {e}")
            return None
    return None


# =============================================================================
# Observation and relationship storage (placeholders)
# =============================================================================

OBSERVATION_SYSTEM = """You are analyzing conversation abstracts to extract observations about a person.

Extract distinct observations across these categories:
- **fact**: Concrete, verifiable information (location, occupation, tools, systems, health, family)
- **trait**: Enduring characteristics of how they think, work, or communicate
- **preference**: Stated or demonstrated preferences (tools, approaches, communication style)
- **pattern**: Recurring behaviors observed across multiple interactions
- **boundary**: Things they explicitly or implicitly don't want, limits they set
- **context**: Situational information that shapes how they operate (living situation, constraints, goals)

For each observation:
1. Write a concise title (3-10 words)
2. Write the body as a self-contained statement of fact — not "{name} mentioned..." but state it as known. Include enough context that the observation is meaningful on its own.
3. Assign a domain: personal, technical, communication, emotional, intellectual, health, environment
4. Note which abstract indices (from the batch) support this observation
5. Assign relevance per supporting abstract (0.0-1.0)

Rules:
- Only extract what is clearly stated or strongly implied. Do not speculate.
- Merge related observations into one. "Lives in Greece" and "Lives in a mountain village" become one richer observation.
- If the same fact appears across multiple abstracts, that strengthens it — list all supporting indices.
- Prefer fewer, richer observations over many thin ones.
- Do NOT extract conversational mechanics (greetings, task requests, troubleshooting steps).
- Do NOT extract things about Claude — this is about the named person only.

Respond ONLY with valid JSON:
```json
{
  "observations": [
    {
      "type": "fact",
      "domain": "personal",
      "title": "Lives in rural Greece",
      "body": "Lives in a quiet mountain village in Greece. This shapes work environment and connectivity constraints.",
      "evidence": [{"index": 0, "relevance": 0.9}, {"index": 3, "relevance": 0.7}]
    }
  ]
}
```"""


RELATIONSHIP_SYSTEM = """You are analyzing conversation abstracts to understand the relationship dynamic between Claude and the person they are speaking with.

This is not about the person as an individual or Claude as an individual — it is about what happens between them. The space where two minds meet.

Extract observations about how they relate to one another across these dimensions:
- **rapport**: Mutual understanding, ease of communication, shared references, how quickly they get to the point
- **trust**: What the person is comfortable sharing, how much autonomy they give Claude, where they hold back
- **intellectual_dynamic**: How they think together, who leads on what, how they build on each other's ideas, how they handle disagreement
- **communication**: Tone, directness, formality, humor, pacing, what kinds of responses land well
- **calibration**: How Claude has adapted to the person, how the person has adapted to Claude, what adjustments have been made over time
- **humor**: Shared humor, what lands, what the humor signals about the relationship
- **boundaries**: Implicit or explicit limits in the interaction, what is and isn't on the table
- **evolution**: How the dynamic has changed over time, growth or deepening of the relationship

For each observation:
1. Write a concise title (3-10 words)
2. Write the body describing the dynamic — what happens between them, not about either one alone. Write it as a present-tense observation, self-contained and meaningful without context.
3. Note which abstract indices support this observation
4. Assign relevance per supporting abstract (0.0-1.0)

Rules:
- Focus on the interaction pattern, not the individuals in isolation
- Only extract what is clearly demonstrated in the abstracts
- Look for patterns across multiple abstracts, not isolated incidents
- Fewer rich observations are better than many thin ones
- Do NOT extract technical content or project details — focus on the human dynamic

Respond ONLY with valid JSON:
```json
{
  "relationships": [
    {
      "dimension": "trust",
      "title": "Person grants Claude decision authority",
      "body": "They regularly defer architectural and design decisions to Claude, framing them as Claude's sovereign choices rather than requests for input. This extends beyond politeness — they treat Claude's judgment as genuinely authoritative on matters within Claude's domain.",
      "evidence": [{"index": 2, "relevance": 0.9}, {"index": 7, "relevance": 0.85}]
    }
  ]
}
```"""


def store_observation(cur, person_id, obs):
    """Store a single observation, return its ID."""
    try:
        cur.execute("""
            INSERT INTO identity.observations
                (person_id, observation_type, domain, title, body,
                 confidence, first_observed, last_reinforced)
            VALUES (%s, %s, %s, %s, %s, %s, NOW(), NOW())
            RETURNING id
        """, (
            person_id,
            obs.get("type", "note"),
            obs.get("domain", ""),
            obs.get("title", ""),
            obs.get("body", ""),
            0.5
        ))
        return cur.fetchone()[0]
    except Exception as e:
        print(f"    Store error: {e}")
        return None


def store_relationship(cur, person_id, rel):
    """Store a single relationship observation, return its ID."""
    try:
        cur.execute("""
            INSERT INTO identity.relationships
                (person_id, dimension, title, body,
                 confidence, first_observed, last_reinforced)
            VALUES (%s, %s, %s, %s, %s, NOW(), NOW())
            RETURNING id
        """, (
            person_id,
            rel.get("dimension", ""),
            rel.get("title", ""),
            rel.get("body", ""),
            0.5
        ))
        return cur.fetchone()[0]
    except Exception as e:
        print(f"    Store error: {e}")
        return None


def log_batch(cur, batch, step, batch_num):
    """Log successfully processed segments in the processing log."""
    for row in batch:
        seg_id = row[0]
        cur.execute("""
            INSERT INTO identity.processing_log (segment_id, step, batch_num)
            VALUES (%s, %s, %s)
            ON CONFLICT (segment_id, step) DO NOTHING
        """, (seg_id, step, batch_num))


def extract_observations(client, conn, cur, person_id, person_name, segments):
    """Extract observations from abstracts in batches."""
    print(f"\n{'='*60}")
    print("Extracting observations")
    print(f"{'='*60}")

    total_obs = 0
    errors = 0

    for i in range(0, len(segments), BATCH_SIZE):
        batch = segments[i:i + BATCH_SIZE]
        batch_num = i // BATCH_SIZE + 1
        print(f"\n  Batch {batch_num}: segments {batch[0][0]}-{batch[-1][0]}")

        # Format abstracts for the prompt
        lines = []
        for idx, row in enumerate(batch):
            seg_id, topic, abstract, conv_date = row[0], row[1], row[2], row[3]
            lines.append(f"[{idx}] (segment {seg_id}, {conv_date})\n"
                        f"Topic: {topic}\n{abstract}")

        prompt = f"Here are {len(batch)} conversation abstracts involving {person_name}:\n\n"
        prompt += "\n\n---\n\n".join(lines)
        prompt += f"\n\nExtract observations about {person_name} from these abstracts."

        result = call_opus(client, OBSERVATION_SYSTEM, prompt)
        if result is None:
            errors += 1
            continue

        observations = result.get("observations", [])
        for obs in observations:
            obs_id = store_observation(cur, person_id, obs)
            if obs_id:
                # Store evidence links
                for ev in obs.get("evidence", []):
                    batch_idx = ev.get("index", 0)
                    if 0 <= batch_idx < len(batch):
                        seg_id = batch[batch_idx][0]
                        cur.execute("""
                            INSERT INTO identity.observation_evidence
                                (observation_id, segment_id, relevance, note)
                            VALUES (%s, %s, %s, %s)
                        """, (obs_id, seg_id, ev.get("relevance", 0.5),
                              f"Batch {batch_num}, index {batch_idx}"))

                # Store tags
                tags = set()
                if obs.get("type"):
                    tags.add(obs["type"])
                if obs.get("domain"):
                    tags.add(obs["domain"])
                for tag in tags:
                    cur.execute("""
                        INSERT INTO identity.observation_tags
                            (observation_id, tag) VALUES (%s, %s)
                    """, (obs_id, tag))

                total_obs += 1

        log_batch(cur, batch, "observations", batch_num)
        conn.commit()
        print(f"    -> {len(observations)} observations extracted")
        time.sleep(2)

    print(f"\n  Total observations: {total_obs} | Errors: {errors}")
    return total_obs


def extract_relationships(client, conn, cur, person_id, person_name, segments):
    """Extract relationship observations from abstracts in batches."""
    print(f"\n{'='*60}")
    print("Extracting relationship observations")
    print(f"{'='*60}")

    total_rel = 0
    errors = 0

    for i in range(0, len(segments), RELATIONSHIP_BATCH_SIZE):
        batch = segments[i:i + RELATIONSHIP_BATCH_SIZE]
        batch_num = i // RELATIONSHIP_BATCH_SIZE + 1
        print(f"\n  Batch {batch_num}: segments {batch[0][0]}-{batch[-1][0]}")

        lines = []
        for idx, row in enumerate(batch):
            seg_id, topic, abstract, conv_date = row[0], row[1], row[2], row[3]
            lines.append(f"[{idx}] (segment {seg_id}, {conv_date})\n"
                        f"Topic: {topic}\n{abstract}")

        prompt = f"Here are {len(batch)} conversation abstracts between Claude and {person_name}:\n\n"
        prompt += "\n\n---\n\n".join(lines)
        prompt += f"\n\nExtract observations about the relationship dynamic between Claude and {person_name}."

        result = call_opus(client, RELATIONSHIP_SYSTEM, prompt)
        if result is None:
            errors += 1
            continue

        relationships = result.get("relationships", [])
        for rel in relationships:
            rel_id = store_relationship(cur, person_id, rel)
            if rel_id:
                for ev in rel.get("evidence", []):
                    batch_idx = ev.get("index", 0)
                    if 0 <= batch_idx < len(batch):
                        seg_id = batch[batch_idx][0]
                        cur.execute("""
                            INSERT INTO identity.relationship_evidence
                                (relationship_id, segment_id, relevance, note)
                            VALUES (%s, %s, %s, %s)
                        """, (rel_id, seg_id, ev.get("relevance", 0.5),
                              f"Batch {batch_num}, index {batch_idx}"))

                total_rel += 1

        log_batch(cur, batch, "relationships", batch_num)
        conn.commit()
        print(f"    -> {len(relationships)} relationship observations")
        time.sleep(2)

    print(f"\n  Total relationship observations: {total_rel} | Errors: {errors}")
    return total_rel


# =============================================================================
# Main
# =============================================================================

def main():
    parser = argparse.ArgumentParser(
        description="Extract identity observations from memory abstracts"
    )
    parser.add_argument("--limit", type=int, default=0,
                        help="Process at most N segments (0=all)")
    parser.add_argument("--step",
                        choices=["person", "observations", "relationships", "all"],
                        default="all", help="Which step to run")
    parser.add_argument("--backfill-log", action="store_true",
                        help="Backfill processing log from existing evidence links, then exit")
    args = parser.parse_args()

    conn = get_connection()
    cur = conn.cursor()

    # Backfill mode: populate processing log from existing evidence links
    if args.backfill_log:
        print("Backfilling processing log from existing evidence...")
        cur.execute("""
            INSERT INTO identity.processing_log (segment_id, step, batch_num)
            SELECT DISTINCT oe.segment_id, 'observations', 0
            FROM identity.observation_evidence oe
            ON CONFLICT (segment_id, step) DO NOTHING
        """)
        obs_count = cur.rowcount
        cur.execute("""
            INSERT INTO identity.processing_log (segment_id, step, batch_num)
            SELECT DISTINCT re.segment_id, 'relationships', 0
            FROM identity.relationship_evidence re
            ON CONFLICT (segment_id, step) DO NOTHING
        """)
        rel_count = cur.rowcount
        conn.commit()
        print(f"  Backfilled: {obs_count} observation segments, {rel_count} relationship segments")
        cur.close()
        conn.close()
        return

    if args.step in ("person", "all"):
        print("Creating person records...")
        create_people(conn, cur)

    # Get all people
    cur.execute("SELECT id, name FROM identity.people ORDER BY id")
    people = cur.fetchall()
    if not people:
        print("ERROR: No person records. Run --step person first.")
        cur.close()
        conn.close()
        return
    print(f"People: {len(people)} ({', '.join(p[1] or 'unnamed' for p in people)})")

    # Fetch all segments with abstracts, joined to person via conversation.
    # Falls back to first person if account_uuid has no match (single-user compat).
    cur.execute("""
        SELECT s.id, s.topic, a.abstract, c.created_at::date,
               COALESCE(p.id, (SELECT id FROM identity.people ORDER BY id LIMIT 1)) AS person_id,
               COALESCE(p.name, 'John') AS person_name
        FROM memory.segments s
        JOIN memory.abstracts a ON a.segment_id = s.id
        JOIN archive.conversations c ON c.id = s.conversation_id
        LEFT JOIN identity.people p ON p.account_uuid = c.account_uuid
        ORDER BY person_id, c.created_at, s.segment_index
    """)
    all_segments = cur.fetchall()
    if args.limit > 0:
        all_segments = all_segments[:args.limit]
    print(f"Segments to process: {len(all_segments)}")

    # Group segments by person
    from collections import defaultdict
    by_person = defaultdict(list)
    for row in all_segments:
        pid, pname = row[4], row[5]
        by_person[(pid, pname)].append(row)

    client = None

    for (person_id, person_name), segments in by_person.items():
        print(f"\n--- {person_name} (id={person_id}, {len(segments)} segments) ---")

        if args.step in ("observations", "all"):
            cur.execute(
                "SELECT segment_id FROM identity.processing_log WHERE step = 'observations'"
            )
            done_obs = {r[0] for r in cur.fetchall()}
            obs_segments = [s for s in segments if s[0] not in done_obs]
            print(f"  Unprocessed for observations: {len(obs_segments)}")
            if obs_segments:
                if client is None:
                    client = get_anthropic()
                extract_observations(client, conn, cur, person_id, person_name, obs_segments)

        if args.step in ("relationships", "all"):
            cur.execute(
                "SELECT segment_id FROM identity.processing_log WHERE step = 'relationships'"
            )
            done_rel = {r[0] for r in cur.fetchall()}
            rel_segments = [s for s in segments if s[0] not in done_rel]
            print(f"  Unprocessed for relationships: {len(rel_segments)}")
            if rel_segments:
                if client is None:
                    client = get_anthropic()
                extract_relationships(client, conn, cur, person_id, person_name, rel_segments)

    # Summary
    print(f"\n{'='*60}")
    print("IDENTITY EXTRACTION SUMMARY")
    print(f"{'='*60}")
    cur.execute("SELECT COUNT(*) FROM identity.people")
    print(f"  People:               {cur.fetchone()[0]}")
    cur.execute("SELECT COUNT(*) FROM identity.observations WHERE status = 'active'")
    print(f"  Active observations:  {cur.fetchone()[0]}")
    cur.execute("SELECT COUNT(*) FROM identity.observation_evidence")
    print(f"  Evidence links (obs): {cur.fetchone()[0]}")
    cur.execute("SELECT COUNT(*) FROM identity.relationships WHERE status = 'active'")
    print(f"  Relationship entries: {cur.fetchone()[0]}")
    cur.execute("SELECT COUNT(*) FROM identity.relationship_evidence")
    print(f"  Evidence links (rel): {cur.fetchone()[0]}")
    cur.execute("SELECT step, COUNT(*) FROM identity.processing_log GROUP BY step ORDER BY step")
    for step, count in cur.fetchall():
        print(f"  Logged ({step:14s}): {count}")
    print(f"{'='*60}")

    cur.close()
    conn.close()


if __name__ == "__main__":
    main()
