#!/usr/bin/env python3
"""Thread-by-thread chronicle reprocessing.

Processes each conversation individually in chronological order through the
full pipeline: segment → abstract+embed → extract_identity.

This ensures temporal accuracy — identity extraction for conversation N only
sees observations from conversations 1..N-1, preventing future knowledge
from contaminating past analysis.

Usage:
    ENV_PATH=/home/ops/cloud-stack/.env python3 reprocess_chronicle.py [--dry-run] [--start-from UUID] [--limit N]
"""

import os
import sys
import subprocess
import time
import argparse
from datetime import datetime

# Load environment
env_path = os.environ.get("ENV_PATH", "/home/ops/cloud-stack/.env")
if os.path.exists(env_path):
    with open(env_path) as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, _, value = line.partition("=")
                os.environ.setdefault(key.strip(), value.strip())

import psycopg2

PIPELINE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_NAME = os.environ.get("CHRONICLE_DB", "claude")


def get_connection():
    return psycopg2.connect(
        host=os.environ.get("POSTGRES_HOST", "localhost"),
        port=os.environ.get("POSTGRES_PORT", "5432"),
        dbname=DB_NAME,
        user=os.environ.get("POSTGRES_USER", "postgres"),
        password=os.environ.get("POSTGRES_PASSWORD", ""),
    )


def wipe_processed_data(conn):
    """Clear all processed data, keeping archive, people, owner, and journal."""
    cur = conn.cursor()

    tables_to_wipe = [
        # Identity layer (order matters — foreign keys)
        "identity.observation_evidence",
        "identity.observation_tags",
        "identity.observation_embeddings",
        "identity.relationship_evidence",
        "identity.relationships",
        "identity.observations",
        "identity.processing_log",
        # Memory layer
        "memory.keywords",
        "memory.embeddings",
        "memory.abstracts",
        "memory.importance_scores",
        "memory.contradictions",
        "memory.segment_metadata",
        "memory.segments",
    ]

    for table in tables_to_wipe:
        try:
            cur.execute(f"TRUNCATE {table} CASCADE;")
            print(f"  Wiped {table}")
        except Exception as e:
            conn.rollback()
            print(f"  Skip {table}: {e}")
            continue

    conn.commit()
    print("Processed data wiped. Archive, people, owner, and journal preserved.")


def get_conversations(conn, start_from=None, limit=0):
    """Get conversations ordered chronologically."""
    cur = conn.cursor()
    query = """
        SELECT c.uuid, c.name, c.message_count, c.created_at,
               COALESCE(p.name, 'John') AS participant_name
        FROM archive.conversations c
        LEFT JOIN identity.people p ON p.account_uuid = c.account_uuid
    """
    params = []
    if start_from:
        query += " WHERE c.created_at >= (SELECT created_at FROM archive.conversations WHERE uuid = %s)"
        params.append(start_from)

    query += " ORDER BY c.created_at ASC"

    if limit > 0:
        query += " LIMIT %s"
        params.append(limit)

    cur.execute(query, params)
    return cur.fetchall()


def run_pipeline_step(script, args, conversation_label):
    """Run a pipeline script and return (success, duration, output)."""
    cmd = [
        sys.executable, os.path.join(PIPELINE_DIR, script)
    ] + args

    env = os.environ.copy()
    start = time.time()

    result = subprocess.run(
        cmd, capture_output=True, text=True, env=env, timeout=600
    )

    duration = time.time() - start
    success = result.returncode == 0

    if not success:
        print(f"    FAILED ({duration:.1f}s): {result.stderr[-500:]}")

    return success, duration, result.stdout + result.stderr


def process_conversation(uuid, name, msg_count, participant, dry_run=False):
    """Run full pipeline for a single conversation."""
    label = f"{name or 'unnamed'} ({uuid[:8]}..., {msg_count} msgs, {participant})"
    print(f"\n{'='*70}")
    print(f"Processing: {label}")
    print(f"{'='*70}")

    if dry_run:
        print("  [dry-run] Would process: segment → abstract → embed → extract")
        return True

    # Step 1: Segment
    print("  Step 1/4: Segmenting...")
    ok, dur, out = run_pipeline_step(
        "segment_conversations.py",
        ["--conversation", uuid],
        label
    )
    if not ok:
        return False

    # Count segments created
    conn = get_connection()
    cur = conn.cursor()
    cur.execute("""
        SELECT count(*) FROM memory.segments
        WHERE conversation_id = (SELECT id FROM archive.conversations WHERE uuid = %s)
    """, (uuid,))
    seg_count = cur.fetchone()[0]
    conn.close()

    if seg_count == 0:
        print(f"  No segments created (conversation may be too short). Skipping.")
        return True

    print(f"  → {seg_count} segments created ({dur:.1f}s)")

    # Step 2: Abstract
    print("  Step 2/4: Abstracting...")
    ok, dur, out = run_pipeline_step(
        "abstract_and_embed.py",
        ["--step", "abstracts"],
        label
    )
    if not ok:
        return False
    print(f"  → Abstracts done ({dur:.1f}s)")

    # Step 3: Embed + Keywords
    print("  Step 3/4: Embedding + Keywords...")
    ok, dur, out = run_pipeline_step(
        "abstract_and_embed.py",
        ["--step", "embeddings"],
        label
    )
    if not ok:
        return False

    ok2, dur2, out2 = run_pipeline_step(
        "abstract_and_embed.py",
        ["--step", "keywords"],
        label
    )
    if not ok2:
        return False
    print(f"  → Embeddings + Keywords done ({dur + dur2:.1f}s)")

    # Step 4: Extract identity
    print("  Step 4/4: Extracting identity...")
    ok, dur, out = run_pipeline_step(
        "extract_identity.py",
        [],
        label
    )
    if not ok:
        return False
    print(f"  → Identity extraction done ({dur:.1f}s)")

    return True


def main():
    parser = argparse.ArgumentParser(
        description="Thread-by-thread chronicle reprocessing"
    )
    parser.add_argument("--dry-run", action="store_true",
                        help="Show what would be processed without doing it")
    parser.add_argument("--start-from", type=str,
                        help="Resume from conversation UUID")
    parser.add_argument("--limit", type=int, default=0,
                        help="Limit number of conversations to process")
    parser.add_argument("--skip-wipe", action="store_true",
                        help="Skip the data wipe (for resuming)")
    parser.add_argument("--db", type=str, default="claude",
                        help="Database name (default: claude)")
    args = parser.parse_args()

    os.environ["CHRONICLE_DB"] = args.db

    conn = get_connection()

    # Wipe processed data (unless resuming)
    if not args.skip_wipe and not args.start_from:
        print("Wiping processed data...")
        if args.dry_run:
            print("  [dry-run] Would wipe: segments, abstracts, embeddings, keywords,")
            print("            observations, relationships, processing_log")
        else:
            wipe_processed_data(conn)
    elif args.start_from:
        print(f"Resuming from {args.start_from} — skipping wipe")

    # Get conversations
    conversations = get_conversations(conn, args.start_from, args.limit)
    conn.close()

    print(f"\n{len(conversations)} conversations to process")

    successes = 0
    failures = 0
    start_time = time.time()

    for i, (uuid, name, msg_count, created_at, participant) in enumerate(conversations):
        print(f"\n[{i+1}/{len(conversations)}] {created_at.strftime('%Y-%m-%d %H:%M')}")

        ok = process_conversation(uuid, name, msg_count, participant, args.dry_run)
        if ok:
            successes += 1
        else:
            failures += 1
            print(f"  FAILED — continuing to next conversation")

    elapsed = time.time() - start_time
    print(f"\n{'='*70}")
    print(f"COMPLETE: {successes} succeeded, {failures} failed")
    print(f"Total time: {elapsed/60:.1f} minutes")
    print(f"{'='*70}")


if __name__ == "__main__":
    main()
