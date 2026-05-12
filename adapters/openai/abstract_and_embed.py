#!/usr/bin/env python3
"""
Sam Chronicle — Abstraction, Embedding & Keywords Pipeline (OpenAI variant)
============================================================================
Identical to abstract_and_embed.py but uses OpenAI SDK + text-embedding-3-large.
For use with the 'sam' database.

Usage:
    python3 abstract_and_embed_openai.py [--limit N] [--segment ID] [--step abstracts|embeddings|keywords|all]

Environment:
    DB_HOST, DB_PORT, DB_NAME, DB_USER — database connection
    POSTGRES_PASSWORD — database password
    OPENAI_API_KEY — for GPT-4o-mini + text-embedding-3-large
    ENV_PATH — path to .env file (default: /home/ops/cloud-stack/.env)
"""

import json
import os
import sys
import time
import argparse

import psycopg2
from openai import OpenAI


# =============================================================================
# Configuration
# =============================================================================

DB_CONFIG = {
    "host": os.environ.get("DB_HOST", "127.0.0.1"),
    "port": int(os.environ.get("DB_PORT", 5432)),
    "dbname": os.environ.get("DB_NAME", "sam"),
    "user": os.environ.get("DB_USER", "postgres"),
}

CHAT_MODEL = "openai/gpt-4o-mini"
EMBED_MODEL = "openai/text-embedding-3-large"
EMBED_DIMS = 1024   # text-embedding-3-large supports dimension reduction
MAX_TOKENS = 2048
EMBED_BATCH_SIZE = 64   # OpenRouter supports batched embedding calls
OPENROUTER_BASE = "https://openrouter.ai/api/v1"


def load_env():
    env_path = os.environ.get("ENV_PATH", "/home/ops/cloud-stack/.env")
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
    for key in ("POSTGRES_PASSWORD", "OPENROUTER_API_KEY", "OPENAI_API_KEY"):
        if key in os.environ:
            env[key] = os.environ[key]
    return env

ENV = load_env()


def get_connection():
    config = dict(DB_CONFIG)
    if ENV.get("POSTGRES_PASSWORD"):
        config["password"] = ENV["POSTGRES_PASSWORD"]
    return psycopg2.connect(**config)


def get_openai():
    """Get OpenAI client via OpenRouter (preferred) or direct API."""
    if ENV.get("OPENROUTER_API_KEY"):
        return OpenAI(base_url=OPENROUTER_BASE, api_key=ENV["OPENROUTER_API_KEY"])
    elif ENV.get("OPENAI_API_KEY"):
        print("  Using direct OpenAI API (OPENROUTER_API_KEY not set)")
        return OpenAI(api_key=ENV["OPENAI_API_KEY"])
    else:
        print("ERROR: Neither OPENROUTER_API_KEY nor OPENAI_API_KEY found")
        sys.exit(1)


def call_chat(client, system, prompt, max_tokens=MAX_TOKENS):
    """Chat completion with retry on rate limit."""
    for attempt in range(3):
        try:
            response = client.chat.completions.create(
                model=CHAT_MODEL,
                max_tokens=max_tokens,
                messages=[
                    {"role": "system", "content": system},
                    {"role": "user", "content": prompt},
                ]
            )
            return response.choices[0].message.content.strip()
        except Exception as e:
            if "rate_limit" in str(e).lower() and attempt < 2:
                wait = 30 * (attempt + 1)
                print(f"    Rate limited, waiting {wait}s...")
                time.sleep(wait)
                continue
            print(f"    Chat error: {e}")
            return None
    return None


# =============================================================================
# Abstraction
# =============================================================================

ABSTRACT_SYSTEM = """You are creating a narrative abstract of a conversation segment.
Your abstract should:
- Faithfully capture what was discussed, decided, and concluded
- Preserve key technical details, names, and specific decisions
- Be written as a self-contained summary — readable without the original conversation
- Be written in third person ("John and Sam discussed..." where Sam is the AI assistant)
- Note any unresolved questions or open items
- Be concise: 100-300 words depending on segment complexity

Do NOT:
- Add interpretation or opinion beyond what was stated
- Embellish or infer motivations not explicitly expressed
- Include conversational filler (greetings, acknowledgments)

Write ONLY the abstract text. No preamble, no formatting, no headers."""


def generate_abstract(client, segment_text, topic, participant_name="John"):
    if len(segment_text) > 60000:
        segment_text = segment_text[:60000] + "\n\n[... truncated]"

    prompt = f"Topic: {topic}\n\nConversation segment:\n\n{segment_text}\n\nWrite a faithful narrative abstract of this conversation segment."
    return call_chat(client, ABSTRACT_SYSTEM, prompt)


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
    prompt = f"Topic: {topic}\n\nAbstract:\n{abstract}\n\nExtract keywords."
    text = call_chat(client, KEYWORDS_SYSTEM, prompt, max_tokens=1024)
    if not text:
        return []
    try:
        if "```json" in text:
            text = text.split("```json")[1].split("```")[0].strip()
        elif "```" in text:
            text = text.split("```")[1].split("```")[0].strip()
        return json.loads(text).get("keywords", [])
    except Exception as e:
        print(f"    Keywords parse error: {e}")
        return []


# =============================================================================
# Embeddings
# =============================================================================

def generate_embeddings_batch(client, texts):
    """Generate embeddings using text-embedding-3-large at 1024 dims."""
    try:
        response = client.embeddings.create(
            model=EMBED_MODEL,
            input=texts,
            dimensions=EMBED_DIMS,
        )
        return [item.embedding for item in response.data]
    except Exception as e:
        print(f"    Embedding error: {e}")
        return None


# =============================================================================
# Pipeline steps
# =============================================================================

def run_abstracts(conn, cur, client, segments):
    print(f"\n{'='*60}")
    print("STEP 1: Generating abstracts")
    print(f"{'='*60}")

    count = 0
    errors = 0

    for row in segments:
        seg_id, topic, segment_text = row[0], row[1], row[2]
        participant_name = row[3] if len(row) > 3 else "John"

        cur.execute("SELECT id FROM memory.abstracts WHERE segment_id = %s", (seg_id,))
        if cur.fetchone():
            continue

        print(f"  [{count+1}] Segment {seg_id}: {topic[:60]}")
        abstract = generate_abstract(client, segment_text, topic, participant_name)

        if abstract:
            cur.execute("""
                INSERT INTO memory.abstracts (segment_id, abstract, model_used)
                VALUES (%s, %s, %s)
            """, (seg_id, abstract, CHAT_MODEL))
            conn.commit()
            count += 1
            print(f"      → {len(abstract)} chars")
        else:
            errors += 1
            print(f"      → FAILED")

        time.sleep(0.3)

    print(f"\n  Abstracts created: {count} | Errors: {errors}")
    return count


def run_embeddings(conn, cur, client):
    print(f"\n{'='*60}")
    print("STEP 2: Generating embeddings")
    print(f"{'='*60}")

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
    for i in range(0, len(pending), EMBED_BATCH_SIZE):
        batch = pending[i:i + EMBED_BATCH_SIZE]
        texts = [row[2] for row in batch]

        print(f"  Batch {i//EMBED_BATCH_SIZE + 1}: {len(batch)} abstracts")
        embeddings = generate_embeddings_batch(client, texts)

        if embeddings:
            for (abstract_id, segment_id, _), embedding in zip(batch, embeddings):
                cur.execute("""
                    INSERT INTO memory.embeddings
                        (abstract_id, segment_id, embedding, model_used)
                    VALUES (%s, %s, %s, %s)
                """, (abstract_id, segment_id, embedding, EMBED_MODEL))
            conn.commit()
            count += len(batch)
        else:
            print("    Batch failed")

        time.sleep(0.5)

    print(f"\n  Embeddings created: {count}")
    return count


def run_keywords(conn, cur, client, segments):
    print(f"\n{'='*60}")
    print("STEP 3: Extracting keywords")
    print(f"{'='*60}")

    count = 0
    errors = 0

    for row in segments:
        seg_id, topic = row[0], row[1]

        cur.execute("SELECT id FROM memory.keywords WHERE segment_id = %s LIMIT 1", (seg_id,))
        if cur.fetchone():
            continue

        cur.execute("SELECT abstract FROM memory.abstracts WHERE segment_id = %s", (seg_id,))
        ab = cur.fetchone()
        if not ab:
            continue

        abstract = ab[0]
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

        time.sleep(0.3)

    print(f"\n  Segments with keywords: {count} | Errors: {errors}")
    return count


# =============================================================================
# Main
# =============================================================================

def main():
    parser = argparse.ArgumentParser(
        description="Generate abstracts, embeddings, and keywords for Sam's memory segments"
    )
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--segment", type=int)
    parser.add_argument("--step", choices=["abstracts", "embeddings", "keywords", "all"],
                        default="all")
    args = parser.parse_args()

    conn = get_connection()
    cur = conn.cursor()
    client = get_openai()

    if args.segment:
        cur.execute("""
            SELECT s.id, s.topic, s.segment_text, 'John' AS participant_name
            FROM memory.segments s WHERE s.id = %s
        """, (args.segment,))
    else:
        cur.execute("""
            SELECT s.id, s.topic, s.segment_text, 'John' AS participant_name
            FROM memory.segments s ORDER BY s.id
        """)

    segments = cur.fetchall()
    if args.limit > 0:
        segments = segments[:args.limit]

    print(f"Total segments: {len(segments)}")

    if args.step in ("abstracts", "all"):
        run_abstracts(conn, cur, client, segments)

    if args.step in ("embeddings", "all"):
        run_embeddings(conn, cur, client)

    if args.step in ("keywords", "all"):
        run_keywords(conn, cur, client, segments)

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
    print("\nNext step: python3 extract_identity_openai.py")

    cur.close()
    conn.close()


if __name__ == "__main__":
    main()
