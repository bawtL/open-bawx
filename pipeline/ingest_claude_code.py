#!/usr/bin/env python3
"""
Claude Code — Transcript Ingestion
====================================
Loads Claude Code JSONL session transcripts into the archive schema of the claude DB.

Claude Code stores conversations as JSONL files in ~/.claude/projects/<project-id>/.
Each file is one session. Message types: user, assistant, progress, system,
file-history-snapshot, queue-operation. We ingest user and assistant messages.

Multi-day sessions are split into one conversation per day, so the segmentation
pipeline gets manageable chunks instead of a 14MB monolith.

Idempotent: safe to re-run. Skips existing records via UUID conflict handling.

Usage:
    python3 ingest_claude_code.py ~/.claude/projects/<your-claude-projects-dir>/
    python3 ingest_claude_code.py ~/.claude/projects/<your-claude-projects-dir>/549e14c5.jsonl

Requires: psycopg2
"""

import json
import os
import re
import sys
import glob
from collections import defaultdict
from datetime import datetime, timezone
from psycopg2.extras import Json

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


def load_env():
    """Load environment from .env file for DB password."""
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
    for key in ("POSTGRES_PASSWORD",):
        if key in os.environ:
            env[key] = os.environ[key]
    return env


ENV = load_env()


def get_connection():
    config = dict(DB_CONFIG)
    if ENV.get("POSTGRES_PASSWORD"):
        config["password"] = ENV["POSTGRES_PASSWORD"]
    return psycopg2.connect(**config)


# =============================================================================
# Schema migration
# =============================================================================

def ensure_source_column(cur):
    """Add source column to archive.conversations if it doesn't exist."""
    cur.execute("""
        SELECT column_name FROM information_schema.columns
        WHERE table_schema = 'archive' AND table_name = 'conversations'
          AND column_name = 'source'
    """)
    if not cur.fetchone():
        cur.execute("""
            ALTER TABLE archive.conversations
            ADD COLUMN source TEXT NOT NULL DEFAULT 'claude-ai'
        """)
        print("  Added 'source' column to archive.conversations")


# =============================================================================
# JSONL parsing
# =============================================================================

def extract_text(content):
    """Extract visible text from assistant message content blocks.

    Strips thinking blocks and tool_use blocks, keeping only text blocks.
    For tool_result blocks, includes a brief note of what was returned.
    """
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return str(content) if content else ""

    parts = []
    for block in content:
        if not isinstance(block, dict):
            continue
        btype = block.get("type")
        if btype == "text":
            text = block.get("text", "")
            if text.strip():
                parts.append(text)
        elif btype == "tool_result":
            result_content = block.get("content", "")
            if isinstance(result_content, list):
                for sub in result_content:
                    if isinstance(sub, dict) and sub.get("type") == "text":
                        text = sub.get("text", "")
                        if text.strip():
                            parts.append(f"[tool result: {text[:200]}]")
            elif isinstance(result_content, str) and result_content.strip():
                parts.append(f"[tool result: {result_content[:200]}]")

    return "\n\n".join(parts)


def first_user_name(messages):
    """Derive a conversation name from the first real user message."""
    for m in messages:
        if m["sender"] == "human" and m["text"].strip():
            raw = m["text"].strip()
            clean = re.sub(r"<[^>]+>", "", raw).strip()
            if not clean or clean.startswith("Caveat:"):
                continue
            return clean[:120]
    return "Claude Code session"


def parse_file(filepath):
    """Parse a Claude Code JSONL file into a list of day-sessions.

    Multi-day sessions are split by calendar date (UTC). Each day becomes
    its own session dict with independent message indices.

    Returns:
        list of session dicts, each with:
            session_id, name, messages, first_ts, last_ts, models,
            user_count, total_count
        Empty files return an empty list.
    """
    file_session_id = os.path.basename(filepath).replace(".jsonl", "")

    # First pass: parse all messages
    all_messages = []
    with open(filepath, "r", encoding="utf-8") as f:
        for line_num, line in enumerate(f):
            line = line.strip()
            if not line:
                continue
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue

            entry_type = entry.get("type")
            if entry_type not in ("user", "assistant"):
                continue

            msg = entry.get("message", {})
            uuid = entry.get("uuid", f"{file_session_id}-{line_num}")
            ts_raw = entry.get("timestamp")
            ts = None
            if ts_raw:
                try:
                    ts = datetime.fromisoformat(ts_raw.replace("Z", "+00:00"))
                except ValueError:
                    pass

            content = msg.get("content", "")
            model = msg.get("model", "")

            if entry_type == "user":
                sender = "human"
                text = content if isinstance(content, str) else extract_text(content)
            else:
                sender = "assistant"
                text = extract_text(content)

            all_messages.append({
                "uuid": uuid,
                "sender": sender,
                "text": text,
                "content": content,
                "created_at": ts,
                "model": model,
            })

    if not all_messages:
        return []

    # Group messages by date (UTC)
    by_date = defaultdict(list)
    no_date = []
    for m in all_messages:
        if m["created_at"]:
            day = m["created_at"].strftime("%Y-%m-%d")
            by_date[day].append(m)
        else:
            no_date.append(m)

    # Attach undated messages to the first available date
    if no_date and by_date:
        first_day = sorted(by_date.keys())[0]
        by_date[first_day] = no_date + by_date[first_day]
    elif no_date:
        by_date["unknown"] = no_date

    # Build one session per day
    sessions = []
    sorted_days = sorted(by_date.keys())
    single_day = len(sorted_days) == 1

    for day in sorted_days:
        day_messages = by_date[day]

        user_count = sum(1 for m in day_messages if m["sender"] == "human")
        if user_count == 0:
            continue

        models = {m["model"] for m in day_messages if m["model"]}
        timestamps = [m["created_at"] for m in day_messages if m["created_at"]]
        first_ts = min(timestamps) if timestamps else None
        last_ts = max(timestamps) if timestamps else None

        # UUID: use file session_id directly for single-day sessions,
        # append date suffix for multi-day splits
        if single_day:
            session_id = file_session_id
        else:
            session_id = f"{file_session_id}-{day}"

        name = first_user_name(day_messages)

        sessions.append({
            "session_id": session_id,
            "file_session_id": file_session_id,
            "name": name,
            "messages": day_messages,
            "first_ts": first_ts,
            "last_ts": last_ts,
            "models": models,
            "user_count": user_count,
            "total_count": len(day_messages),
        })

    return sessions


# =============================================================================
# Ingestion
# =============================================================================

def ingest(path):
    path = os.path.abspath(os.path.expanduser(path))

    # Collect JSONL files
    if os.path.isfile(path) and path.endswith(".jsonl"):
        files = [path]
    elif os.path.isdir(path):
        files = sorted(glob.glob(os.path.join(path, "*.jsonl")))
    else:
        print(f"ERROR: {path} is not a JSONL file or directory")
        sys.exit(1)

    print(f"Found {len(files)} JSONL files in {path}")

    # Parse all files into day-sessions
    sessions = []
    for f in files:
        day_sessions = parse_file(f)
        if day_sessions:
            print(f"  {os.path.basename(f)[:16]}: {len(day_sessions)} day-session(s)")
            sessions.extend(day_sessions)

    print(f"\nTotal day-sessions with content: {len(sessions)}")
    if not sessions:
        print("Nothing to ingest.")
        return

    conn = get_connection()
    cur = conn.cursor()

    try:
        # ── Step 0: Ensure source column exists ──────────────────────
        print("\n[0/3] Checking schema...")
        ensure_source_column(cur)
        conn.commit()

        # ── Step 1: Register export ──────────────────────────────────
        print("\n[1/3] Registering export...")
        cur.execute("""
            INSERT INTO archive.exports (export_date, file_path, conversation_count)
            VALUES (%s, %s, %s)
            RETURNING id
        """, (datetime.now(timezone.utc), path, len(sessions)))
        export_id = cur.fetchone()[0]
        conn.commit()
        print(f"  Export registered: id={export_id}")

        # ── Step 2: Day-sessions as conversations ────────────────────
        print("\n[2/3] Ingesting day-sessions as conversations...")
        conv_count = 0
        skip_count = 0

        for session in sessions:
            models_str = ", ".join(sorted(session["models"])) if session["models"] else ""
            summary = f"Claude Code | {session['user_count']} user msgs | models: {models_str}"

            cur.execute("""
                INSERT INTO archive.conversations
                    (export_id, uuid, name, summary, account_uuid,
                     created_at, updated_at, message_count, source)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (uuid) DO NOTHING
                RETURNING id
            """, (
                export_id,
                session["session_id"],
                session["name"],
                summary,
                "",
                session["first_ts"],
                session["last_ts"],
                session["total_count"],
                "claude-code",
            ))
            result = cur.fetchone()
            if result:
                conv_count += 1
            else:
                skip_count += 1

        conn.commit()
        print(f"  Ingested: {conv_count} | Skipped (existing): {skip_count}")

        # Build session UUID → conversation id map
        cur.execute("""
            SELECT id, uuid FROM archive.conversations
            WHERE source = 'claude-code'
        """)
        conv_map = {row[1]: row[0] for row in cur.fetchall()}

        # ── Step 3: Messages ─────────────────────────────────────────
        print("\n[3/3] Ingesting messages...")
        msg_count = 0
        msg_skip = 0

        for session in sessions:
            conv_id = conv_map.get(session["session_id"])
            if not conv_id:
                continue

            for idx, msg in enumerate(session["messages"]):
                # Use psycopg2 Json wrapper for proper JSONB escaping
                # Strip null bytes from any string values recursively
                def strip_nulls(obj):
                    if isinstance(obj, str):
                        return obj.replace("\x00", "")
                    elif isinstance(obj, dict):
                        return {k: strip_nulls(v) for k, v in obj.items()}
                    elif isinstance(obj, list):
                        return [strip_nulls(v) for v in obj]
                    return obj
                content_json = Json(strip_nulls(msg["content"]))
                text = (msg["text"] or "").replace("\x00", "")

                cur.execute("""
                    INSERT INTO archive.messages
                        (conversation_id, uuid, sender, text, content,
                         attachments, files, created_at, updated_at, message_index)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (uuid) DO NOTHING
                    RETURNING id
                """, (
                    conv_id,
                    msg["uuid"],
                    msg["sender"],
                    text,
                    content_json,
                    None,
                    None,
                    msg["created_at"],
                    msg["created_at"],
                    idx,
                ))
                result = cur.fetchone()
                if result:
                    msg_count += 1
                else:
                    msg_skip += 1

            conn.commit()

        print(f"  Ingested: {msg_count} | Skipped (existing): {msg_skip}")

        # ── Summary ──────────────────────────────────────────────────
        print("\n" + "=" * 60)
        print("INGESTION COMPLETE")
        print("=" * 60)
        cur.execute("SELECT COUNT(*) FROM archive.conversations WHERE source = 'claude-code'")
        print(f"  Claude Code conversations: {cur.fetchone()[0]}")
        cur.execute("SELECT COUNT(*) FROM archive.conversations WHERE source = 'claude-ai'")
        print(f"  Claude.ai conversations:   {cur.fetchone()[0]}")
        cur.execute("SELECT COUNT(*) FROM archive.messages")
        print(f"  Total messages (all):      {cur.fetchone()[0]}")
        cur.execute("""
            SELECT MIN(c.created_at), MAX(c.created_at)
            FROM archive.conversations c
            WHERE c.source = 'claude-code'
        """)
        row = cur.fetchone()
        if row[0]:
            print(f"  Code date range:           {str(row[0])[:10]} to {str(row[1])[:10]}")
        print("=" * 60)
        print("\nNext step: Run segmentation pipeline on new conversations")

    except Exception as e:
        conn.rollback()
        print(f"\nERROR: {e}")
        raise
    finally:
        cur.close()
        conn.close()


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print("Usage: python3 ingest_claude_code.py <path-to-jsonl-dir-or-file>")
        print("  e.g. python3 ingest_claude_code.py ~/.claude/projects/<your-claude-projects-dir>/")
        sys.exit(1)
    ingest(sys.argv[1])
