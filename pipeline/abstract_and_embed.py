#!/usr/bin/env python3
"""
Claude Memory — Abstraction, Embedding & Keywords Pipeline
===========================================================
Processes memory.segments into:
  1. Narrative abstracts (Haiku)
  2. Vector embeddings (Voyage-3)
  3. Keywords (Haiku)

Resumable: skips segments that already have abstracts/embeddings/keywords.

Usage:
    python3 abstract_and_embed.py [--limit N] [--segment ID] [--step abstracts|embeddings|keywords|all]

Environment:
    DB_HOST, DB_PORT, DB_NAME, DB_USER — database connection
    POSTGRES_PASSWORD — database password
    ANTHROPIC_API_KEY — for Haiku calls
    VOYAGE_API_KEY — for Voyage-3 embeddings
    ENV_PATH — path to .env file
"""

import json
import os
import sys
import time
import argparse

import psycopg2
from anthropic import Anthropic
import voyageai


# =============================================================================
# Configuration
# =============================================================================

DB_CONFIG = {
    "host": os.environ.get("DB_HOST", "127.0.0.1"),
    "port": int(os.environ.get("DB_PORT", 5432)),
    "dbname": os.environ.get("DB_NAME", "claude"),
    "user": os.environ.get("DB_USER", "postgres"),
}

HAIKU_MODEL = "claude-haiku-4-5-20251001"
VOYAGE_MODEL = "voyage-3"
VOYAGE_DIMS = 1024
MAX_TOKENS = 2048

# Voyage batch size (max 128 texts per call)
VOYAGE_BATCH_SIZE = 32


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
    for key in ("POSTGRES_PASSWORD", "ANTHROPIC_API_KEY", "VOYAGE_API_KEY"):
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
    api_key = ENV.get("ANTHROPIC_API_KEY")
    if not api_key:
        print("ERROR: ANTHROPIC_API_KEY not found")
        sys.exit(1)
    return Anthropic(api_key=api_key)


def get_voyage():
    api_key = ENV.get("VOYAGE_API_KEY")
    if not api_key:
        print("ERROR: VOYAGE_API_KEY not found")
        sys.exit(1)
    return voyageai.Client(api_key=api_key)


# =============================================================================
# Abstraction
# =============================================================================

ABSTRACT_SYSTEM = """You are creating a narrative abstract of a conversation segment.
Your abstract should:
- Faithfully capture what was discussed, decided, and concluded
- Preserve key technical details, names, and specific decisions
- Be written as a self-contained summary — readable without the original conversation
- Be written in third person ("{name} and Claude discussed..." where {name} is the participant's name, not "We discussed...")
- Note any unresolved questions or open items
- Be concise: 100-300 words depending on segment complexity

Do NOT:
- Add interpretation or opinion beyond what was stated
- Embellish or infer motivations not explicitly expressed
- Include conversational filler (greetings, acknowledgments)

Write ONLY the abstract text. No preamble, no formatting, no headers."""


def generate_abstract(client, segment_text, topic, participant_name="John"):
    """Generate a narrative abstract for a segment."""
    # Truncate very long segments
    if len(segment_text) > 60000:
        segment_text = segment_text[:60000] + "\n\n[... truncated]"

    prompt = f"""Topic: {topic}

Conversation segment:

{segment_text}

Write a faithful narrative abstract of this conversation segment."""

    system = ABSTRACT_SYSTEM.replace("{name}", participant_name)

    for attempt in range(3):
        try:
            response = client.messages.create(
                model=HAIKU_MODEL,
                max_tokens=MAX_TOKENS,
                system=system,
                messages=[{"role": "user", "content": prompt}]
            )
            return response.content[0].text.strip()
        except Exception as e:
            if "rate_limit" in str(e) and attempt < 2:
                wait = 30 * (attempt + 1)
                print(f"    Rate limited, waiting {wait}s...")
                time.sleep(wait)
                continue
            print(f"    Abstract error: {e}")
            return None


# =============================================================================
# Keywords
# =============================================================================

KEYWORDS_SYSTEM = """Extract 5-15 keywords from this conversation segment abstract.
Keywords should include:
- Technical terms (languages, tools, frameworks, protocols)
- Project names and proper nouns
- Key concepts and themes
- Action items or decision types

Return ONLY valid JSON in this format:
```json
{"keywords": [{"keyword": "term", "relevance": 0.9}, ...]}
```
Relevance is 0.0-1.0 where 1.0 means central to the segment."""


def extract_keywords(client, abstract, topic):
    """Extract keywords from an abstract."""
    prompt = f"""Topic: {topic}

Abstract:
{abstract}

Extract keywords."""

    try:
        response = client.messages.create(
            model=HAIKU_MODEL,
            max_tokens=1024,
            system=KEYWORDS_SYSTEM,
            messages=[{"role": "user", "content": prompt}]
        )
        text = response.content[0].text.strip()

        if "```json" in text:
            text = text.split("```json")[1].split("```")[0].strip()
        elif "```" in text:
            text = text.split("```")[1].split("```")[0].strip()

        result = json.loads(text)
        return result.get("keywords", [])
    except (json.JSONDecodeError, Exception) as e:
        print(f"    Keywords error: {e}")
        return []


# =============================================================================
# Embeddings
# =============================================================================

def generate_embeddings_batch(voyage_client, texts):
    """Generate embeddings for a batch of texts."""
    try:
        result = voyage_client.embed(texts, model=VOYAGE_MODEL, input_type="document")
        return result.embeddings
    except Exception as e:
        print(f"    Embedding error: {e}")
        return None


# =============================================================================
# Pipeline steps
# =============================================================================

def run_abstracts(conn, cur, client, segments):
    """Generate abstracts for segments that don't have them yet."""
    print(f"\n{'='*60}")
    print("STEP 1: Generating abstracts")
    print(f"{'='*60}")

    count = 0
    errors = 0

    for row in segments:
        seg_id, topic, segment_text = row[0], row[1], row[2]
        participant_name = row[3] if len(row) > 3 else "John"
        # Check if already has abstract
        cur.execute("SELECT id FROM memory.abstracts WHERE segment_id = %s", (seg_id,))
        if cur.fetchone():
            continue

        print(f"  [{count+1}] Segment {seg_id}: {topic[:60]}")
        abstract = generate_abstract(client, segment_text, topic, participant_name)

        if abstract:
            cur.execute("""
                INSERT INTO memory.abstracts (segment_id, abstract, model_used)
                VALUES (%s, %s, %s)
            """, (seg_id, abstract, HAIKU_MODEL))
            conn.commit()
            count += 1
            print(f"      → {len(abstract)} chars")
        else:
            errors += 1
            print(f"      → FAILED")

        time.sleep(0.5)

    print(f"\n  Abstracts created: {count} | Errors: {errors}")
    return count


def run_embeddings(conn, cur, voyage_client):
    """Generate embeddings for abstracts that don't have them yet."""
    print(f"\n{'='*60}")
    print("STEP 2: Generating embeddings")
    print(f"{'='*60}")

    # Find abstracts without embeddings
    cur.execute("""
        SELECT a.id, a.segment_id, a.abstract
        FROM memory.abstracts a
        WHERE a.segment_id NOT IN (
            SELECT segment_id FROM memory.embeddings
        )
        ORDER BY a.id
    """)
    pending = cur.fetchall()
    print(f"  Abstracts needing embeddings: {len(pending)}")

    if not pending:
        return 0

    count = 0
    for i in range(0, len(pending), VOYAGE_BATCH_SIZE):
        batch = pending[i:i + VOYAGE_BATCH_SIZE]
        texts = [row[2] for row in batch]

        print(f"  Batch {i//VOYAGE_BATCH_SIZE + 1}: {len(batch)} abstracts")
        embeddings = generate_embeddings_batch(voyage_client, texts)

        if embeddings:
            for (abstract_id, segment_id, _), embedding in zip(batch, embeddings):
                cur.execute("""
                    INSERT INTO memory.embeddings
                        (abstract_id, segment_id, embedding, model_used)
                    VALUES (%s, %s, %s, %s)
                """, (abstract_id, segment_id, embedding, VOYAGE_MODEL))
            conn.commit()
            count += len(batch)
        else:
            print(f"    Batch failed")

        time.sleep(0.5)

    print(f"\n  Embeddings created: {count}")
    return count


def run_keywords(conn, cur, client, segments):
    """Extract keywords for segments that don't have them yet."""
    print(f"\n{'='*60}")
    print("STEP 3: Extracting keywords")
    print(f"{'='*60}")

    count = 0
    errors = 0

    for row in segments:
        seg_id, topic = row[0], row[1]
        # Check if already has keywords
        cur.execute("SELECT id FROM memory.keywords WHERE segment_id = %s LIMIT 1", (seg_id,))
        if cur.fetchone():
            continue

        # Need the abstract for keyword extraction
        cur.execute("SELECT abstract FROM memory.abstracts WHERE segment_id = %s", (seg_id,))
        row = cur.fetchone()
        if not row:
            continue

        abstract = row[0]
        print(f"  [{count+1}] Segment {seg_id}: {topic[:60]}")
        keywords = extract_keywords(client, abstract, topic)

        if keywords:
            for kw in keywords:
                keyword = kw.get("keyword", "").lower().strip()
                relevance = kw.get("relevance", 0.5)
                if keyword:
                    cur.execute("""
                        INSERT INTO memory.keywords (segment_id, keyword, relevance)
                        VALUES (%s, %s, %s)
                    """, (seg_id, keyword, relevance))
            conn.commit()
            count += 1
            print(f"      → {len(keywords)} keywords")
        else:
            errors += 1
            print(f"      → FAILED")

        time.sleep(0.5)

    print(f"\n  Segments with keywords: {count} | Errors: {errors}")
    return count


# =============================================================================
# Main
# =============================================================================

def main():
    parser = argparse.ArgumentParser(
        description="Generate abstracts, embeddings, and keywords for memory segments"
    )
    parser.add_argument("--limit", type=int, default=0,
                        help="Process at most N segments (0=all)")
    parser.add_argument("--segment", type=int,
                        help="Process a specific segment by ID")
    parser.add_argument("--step", choices=["abstracts", "embeddings", "keywords", "all"],
                        default="all", help="Which step to run (default: all)")
    args = parser.parse_args()

    conn = get_connection()
    cur = conn.cursor()

    # Fetch segments to process, with participant name from identity.people
    if args.segment:
        cur.execute("""
            SELECT s.id, s.topic, s.segment_text,
                   COALESCE(p.name, 'John') AS participant_name
            FROM memory.segments s
            JOIN archive.conversations c ON c.id = s.conversation_id
            LEFT JOIN identity.people p ON p.account_uuid = c.account_uuid
            WHERE s.id = %s
        """, (args.segment,))
    else:
        cur.execute("""
            SELECT s.id, s.topic, s.segment_text,
                   COALESCE(p.name, 'John') AS participant_name
            FROM memory.segments s
            JOIN archive.conversations c ON c.id = s.conversation_id
            LEFT JOIN identity.people p ON p.account_uuid = c.account_uuid
            ORDER BY s.id
        """)

    segments = cur.fetchall()
    if args.limit > 0:
        segments = segments[:args.limit]

    print(f"Total segments: {len(segments)}")

    if args.step in ("abstracts", "all"):
        client = get_anthropic()
        run_abstracts(conn, cur, client, segments)

    if args.step in ("embeddings", "all"):
        voyage_client = get_voyage()
        run_embeddings(conn, cur, voyage_client)

    if args.step in ("keywords", "all"):
        if args.step != "all":
            client = get_anthropic()
        else:
            pass  # client already created above
        try:
            client
        except NameError:
            client = get_anthropic()
        run_keywords(conn, cur, client, segments)

    # Final summary
    print(f"\n{'='*60}")
    print("PIPELINE SUMMARY")
    print(f"{'='*60}")
    cur.execute("SELECT COUNT(*) FROM memory.segments")
    print(f"  Segments:    {cur.fetchone()[0]}")
    cur.execute("SELECT COUNT(*) FROM memory.abstracts")
    print(f"  Abstracts:   {cur.fetchone()[0]}")
    cur.execute("SELECT COUNT(*) FROM memory.embeddings")
    print(f"  Embeddings:  {cur.fetchone()[0]}")
    cur.execute("SELECT COUNT(*) FROM memory.keywords")
    print(f"  Keywords:    {cur.fetchone()[0]}")
    print(f"{'='*60}")

    cur.close()
    conn.close()


if __name__ == "__main__":
    main()
