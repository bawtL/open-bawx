#!/usr/bin/env python3
"""
OpenAI/ChatGPT — Conversation Ingestion
=========================================
Loads OpenAI export JSON files into the archive schema of the sam DB.

OpenAI exports conversations as JSON arrays in conversations-NNN.json files.
Each conversation uses a tree-structured 'mapping' with parent/child nodes.
This adapter flattens the tree to linear message order and maps to the
chronicle archive schema.

Respects the 'is_do_not_remember' flag — skips opted-out conversations.

Idempotent: safe to re-run. Skips existing records via UUID conflict handling.

Usage:
    python3 ingest_openai.py /path/to/OpenAI_Export_Data_YYYY-MM-DD/
    python3 ingest_openai.py /path/to/conversations-000.json

Environment:
    DB_HOST, DB_PORT, DB_NAME, DB_USER — database connection
    POSTGRES_PASSWORD — database password
    ENV_PATH — path to .env file
"""

import json
import os
import sys
import glob
from datetime import datetime, timezone

import psycopg2
from psycopg2.extras import Json


# =============================================================================
# Configuration
# =============================================================================

DB_CONFIG = {
    "host": os.environ.get("DB_HOST", "127.0.0.1"),
    "port": int(os.environ.get("DB_PORT", 5432)),
    "dbname": os.environ.get("DB_NAME", "sam"),
    "user": os.environ.get("DB_USER", "postgres"),
}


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
# Tree flattening
# =============================================================================

def flatten_mapping(mapping, current_node_id=None):
    """
    Walk the OpenAI conversation tree from root to current_node,
    returning messages in linear order.

    The mapping is a dict of node_id -> {id, message, parent, children}.
    We find the root (no parent), then walk the tree collecting messages.
    """
    if not mapping:
        return []

    # Find root node (no parent or parent is None)
    root_id = None
    for node_id, node in mapping.items():
        if node.get("parent") is None:
            root_id = node_id
            break

    if root_id is None:
        return []

    # BFS collecting messages in order
    messages = []
    visited = set()
    queue = [root_id]

    while queue:
        node_id = queue.pop(0)
        if node_id in visited:
            continue
        visited.add(node_id)

        node = mapping.get(node_id)
        if not node:
            continue

        msg = node.get("message")
        if msg and msg.get("author", {}).get("role") in ("user", "assistant"):
            content = msg.get("content", {})
            parts = content.get("parts", [])

            # Extract text from parts (skip non-text like images)
            text_parts = []
            for part in parts:
                if isinstance(part, str):
                    text_parts.append(part)
                elif isinstance(part, dict) and part.get("text"):
                    text_parts.append(part["text"])

            text = "\n".join(text_parts).strip()
            if text:
                messages.append({
                    "uuid": msg.get("id", node_id),
                    "sender": msg["author"]["role"],
                    "text": text,
                    "content": content,
                    "created_at": datetime.fromtimestamp(
                        msg["create_time"], tz=timezone.utc
                    ) if msg.get("create_time") else None,
                })

        # Add children to queue
        for child_id in node.get("children", []):
            if child_id not in visited:
                queue.append(child_id)

    return messages


# =============================================================================
# Ingestion
# =============================================================================

def ingest_file(conn, filepath):
    """Ingest a single conversations-NNN.json file."""
    with open(filepath) as f:
        conversations = json.load(f)

    cur = conn.cursor()

    # Ensure export record
    cur.execute(
        """INSERT INTO archive.exports (export_date, file_path, conversation_count)
           VALUES (now(), %s, %s)
           RETURNING id""",
        (filepath, len(conversations))
    )
    export_id = cur.fetchone()[0]

    ingested = 0
    skipped_dnr = 0
    skipped_dup = 0
    skipped_empty = 0

    for convo in conversations:
        # Respect do-not-remember flag
        if convo.get("is_do_not_remember"):
            skipped_dnr += 1
            continue

        conv_uuid = convo.get("id") or convo.get("conversation_id")
        if not conv_uuid:
            continue

        # Check for duplicate
        cur.execute("SELECT id FROM archive.conversations WHERE uuid = %s", (conv_uuid,))
        if cur.fetchone():
            skipped_dup += 1
            continue

        # Flatten messages from tree
        messages = flatten_mapping(
            convo.get("mapping", {}),
            convo.get("current_node")
        )

        if not messages:
            skipped_empty += 1
            continue

        # Determine timestamps
        created_at = None
        updated_at = None
        if convo.get("create_time"):
            created_at = datetime.fromtimestamp(convo["create_time"], tz=timezone.utc)
        if convo.get("update_time"):
            updated_at = datetime.fromtimestamp(convo["update_time"], tz=timezone.utc)

        # Determine source from model slug
        model_slug = convo.get("default_model_slug", "unknown")
        source = f"chatgpt-{model_slug}" if model_slug else "chatgpt"

        # Insert conversation
        cur.execute(
            """INSERT INTO archive.conversations
               (export_id, uuid, name, account_uuid, created_at, updated_at,
                message_count, source)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
               RETURNING id""",
            (export_id, conv_uuid, convo.get("title"),
             convo.get("owner"), created_at, updated_at,
             len(messages), source)
        )
        conv_id = cur.fetchone()[0]

        # Insert messages — prefix msg UUID with conv UUID to handle
        # OpenAI's branch feature which reuses message IDs across conversations
        for idx, msg in enumerate(messages):
            msg_uuid = f"{conv_uuid}:{msg['uuid']}"
            cur.execute(
                """INSERT INTO archive.messages
                   (conversation_id, uuid, sender, text, content,
                    created_at, message_index)
                   VALUES (%s, %s, %s, %s, %s, %s, %s)""",
                (conv_id, msg_uuid, msg["sender"], msg["text"],
                 Json(msg["content"]), msg["created_at"], idx)
            )

        ingested += 1

    conn.commit()
    return {
        "file": os.path.basename(filepath),
        "ingested": ingested,
        "skipped_dnr": skipped_dnr,
        "skipped_dup": skipped_dup,
        "skipped_empty": skipped_empty,
    }


def main():
    if len(sys.argv) < 2:
        print("Usage: python3 ingest_openai.py <path-to-export-dir-or-json>")
        sys.exit(1)

    path = sys.argv[1]

    # Find JSON files
    if os.path.isdir(path):
        files = sorted(glob.glob(os.path.join(path, "conversations-*.json")))
    elif os.path.isfile(path) and path.endswith(".json"):
        files = [path]
    else:
        print(f"ERROR: {path} is not a directory or JSON file")
        sys.exit(1)

    if not files:
        print("No conversations-*.json files found")
        sys.exit(1)

    print(f"Found {len(files)} file(s) to ingest")

    conn = get_connection()

    total = {"ingested": 0, "skipped_dnr": 0, "skipped_dup": 0, "skipped_empty": 0}

    for filepath in files:
        result = ingest_file(conn, filepath)
        for k in total:
            total[k] += result.get(k, 0)
        print(f"  {result['file']}: {result['ingested']} ingested, "
              f"{result['skipped_dup']} dup, {result['skipped_dnr']} DNR, "
              f"{result['skipped_empty']} empty")

    conn.close()

    print(f"\nTotal: {total['ingested']} conversations ingested, "
          f"{total['skipped_dup']} duplicates skipped, "
          f"{total['skipped_dnr']} do-not-remember skipped, "
          f"{total['skipped_empty']} empty skipped")


if __name__ == "__main__":
    main()
