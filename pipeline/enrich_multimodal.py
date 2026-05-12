#!/usr/bin/env python3
"""
Sam Chronicle — Multimodal Enrichment Pipeline
===============================================
Runs on Mac Mini (files are local). Connects to VPS DB via SSH tunnel.

Setup:
    ssh -L 5434:127.0.0.1:5432 aegis -N &
    python3 enrich_multimodal_sam.py [--step inventory|describe|rebuild|all]

Steps:
    inventory  — map asset_pointer IDs to local file paths
    describe   — GPT-4o vision for images; extract text for audio transcriptions
    rebuild    — regenerate segment_text for affected segments, re-abstract/re-embed

Environment:
    DB_HOST, DB_PORT (default 5434 for tunnel), DB_NAME=sam
    OPENROUTER_API_KEY or OPENAI_API_KEY
    ENV_PATH — .env file path (default: ~/.keys)
"""

import base64
import json
import os
import re
import sys
import time
import argparse
from pathlib import Path

import psycopg2
from openai import OpenAI


# =============================================================================
# Configuration
# =============================================================================

EXPORT_DIR = Path("/Users/Shared/Chats/ChatGPT/OpenAI_Export_Data_2026-03-04")

DB_CONFIG = {
    "host": os.environ.get("DB_HOST", "127.0.0.1"),
    "port": int(os.environ.get("DB_PORT", 5434)),   # SSH tunnel port
    "dbname": os.environ.get("DB_NAME", "sam"),
    "user": os.environ.get("DB_USER", "postgres"),
}

VISION_MODEL = "openai/gpt-4o"
EMBED_MODEL = "openai/text-embedding-3-large"
EMBED_DIMS = 1024
CHAT_MODEL = "openai/gpt-4o-mini"
OPENROUTER_BASE = "https://openrouter.ai/api/v1"

VISION_SYSTEM = """You are describing an image that was sent during a conversation between
a person (John) and an AI assistant (Sam/ChatGPT). Provide a concise, factual description
(2-5 sentences) of what the image shows, focusing on content relevant to their conversation.
Include specific details like what objects, plants, text, maps, or structures are visible.
Write ONLY the description. No preamble."""


# =============================================================================
# Setup
# =============================================================================

def load_env():
    env_path = os.environ.get("ENV_PATH", str(Path.home() / ".keys"))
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
    if ENV.get("OPENROUTER_API_KEY"):
        return OpenAI(base_url=OPENROUTER_BASE, api_key=ENV["OPENROUTER_API_KEY"])
    elif ENV.get("OPENAI_API_KEY"):
        return OpenAI(api_key=ENV["OPENAI_API_KEY"])
    else:
        print("ERROR: Neither OPENROUTER_API_KEY nor OPENAI_API_KEY found")
        sys.exit(1)


# =============================================================================
# File inventory
# =============================================================================

def build_file_index():
    """Scan export dir and build {asset_id: path} for all media files."""
    index = {}

    # Top-level image files: file-SERVICE_ID[-description].ext
    for f in EXPORT_DIR.iterdir():
        if f.is_file() and f.name.startswith("file-"):
            # Extract the base ID (first token before any space or second hyphen segment)
            # Filename pattern: file-XXXX or file-XXXX-Description Here.ext
            # asset_pointer: file-service://file-XXXX
            parts = f.name.split("-", 2)
            if len(parts) >= 2:
                file_id = "file-" + parts[1].split(" ")[0].split(".")[0]
                # Build the full asset pointer ID
                asset_id = f"file-service://file-{parts[1].split(' ')[0].split('.')[0]}"
                # If there's a third part, it might contain the rest of the ID
                # Handle: file-Wxb1aUyfy7b3bDPmcT1net-Screenshot...
                # The ID portion is everything before a space or descriptive text
                index[asset_id] = f

    # Top-level sediment image files: file_XXXXXXXX[-suffix].ext
    for f in EXPORT_DIR.iterdir():
        if f.is_file() and f.name.startswith("file_"):
            file_id_match = re.match(r"(file_[0-9a-f]+)", f.stem)
            if file_id_match:
                asset_id = f"sediment://{file_id_match.group(1)}"
                index[asset_id] = f

    # UUID subdirectories contain audio files
    for subdir in EXPORT_DIR.iterdir():
        if subdir.is_dir() and len(subdir.name) == 36:  # UUID format
            audio_dir = subdir / "audio"
            if audio_dir.exists():
                for f in audio_dir.iterdir():
                    if f.suffix == ".wav":
                        # Filename: file_XXXXXXXX-UUID.wav
                        # asset_pointer: sediment://file_XXXXXXXX
                        base = f.stem  # file_XXXXXXXX-UUID
                        file_id_match = re.match(r"(file_[0-9a-f]+)", base)
                        if file_id_match:
                            asset_id = f"sediment://{file_id_match.group(1)}"
                            index[asset_id] = f

    return index


# =============================================================================
# Step 1: Inventory
# =============================================================================

def run_inventory(conn, cur):
    print(f"\n{'='*60}")
    print("STEP 1: File Inventory")
    print(f"{'='*60}")

    file_index = build_file_index()
    print(f"  Local files indexed: {len(file_index)}")

    # Get all multimodal messages
    cur.execute("""
        SELECT uuid, content
        FROM archive.messages
        WHERE content->>'content_type' = 'multimodal_text'
    """)
    messages = cur.fetchall()
    print(f"  Multimodal messages in DB: {len(messages)}")

    inserted = 0
    missing = 0
    audio_extracted = 0

    for msg_uuid, content in messages:
        parts = content.get("parts", [])
        for part in parts:
            if not isinstance(part, dict):
                continue

            ctype = part.get("content_type", "")
            asset_ptr = part.get("asset_pointer")

            if ctype == "image_asset_pointer" and asset_ptr:
                media_type = "image"
                local_path = file_index.get(asset_ptr)
                description = None

                if not local_path:
                    # Try partial match on the ID portion
                    ptr_id = asset_ptr.replace("file-service://", "")
                    for indexed_ptr, path in file_index.items():
                        if ptr_id in indexed_ptr or indexed_ptr.replace("file-service://", "") in ptr_id:
                            local_path = path
                            break

                cur.execute("""
                    INSERT INTO archive.media_assets
                        (message_uuid, asset_pointer, media_type, local_path)
                    VALUES (%s, %s, %s, %s)
                    ON CONFLICT (message_uuid, asset_pointer) DO UPDATE
                        SET local_path = EXCLUDED.local_path
                """, (msg_uuid, asset_ptr, media_type, str(local_path) if local_path else None))

                if local_path:
                    inserted += 1
                else:
                    missing += 1

            elif ctype == "audio_asset_pointer" and asset_ptr:
                media_type = "audio"
                local_path = file_index.get(asset_ptr)

                # Look for adjacent audio_transcription part
                transcription = None
                for other_part in parts:
                    if isinstance(other_part, dict) and other_part.get("content_type") == "audio_transcription":
                        transcription = other_part.get("text", "").strip()
                        break

                cur.execute("""
                    INSERT INTO archive.media_assets
                        (message_uuid, asset_pointer, media_type, local_path, description, model_used)
                    VALUES (%s, %s, %s, %s, %s, %s)
                    ON CONFLICT (message_uuid, asset_pointer) DO UPDATE
                        SET local_path = EXCLUDED.local_path,
                            description = EXCLUDED.description,
                            model_used = EXCLUDED.model_used
                """, (msg_uuid, asset_ptr, media_type, str(local_path) if local_path else None,
                      transcription, "extracted" if transcription else None))

                if transcription:
                    audio_extracted += 1

    conn.commit()

    print(f"\n  Images linked:           {inserted}")
    print(f"  Images missing locally:  {missing}")
    print(f"  Audio transcriptions:    {audio_extracted}")

    cur.execute("SELECT count(*) FROM archive.media_assets WHERE media_type='image'")
    print(f"\n  DB: image assets:  {cur.fetchone()[0]}")
    cur.execute("SELECT count(*) FROM archive.media_assets WHERE media_type='audio'")
    print(f"  DB: audio assets:  {cur.fetchone()[0]}")
    cur.execute("SELECT count(*) FROM archive.media_assets WHERE local_path IS NOT NULL")
    print(f"  DB: have local path: {cur.fetchone()[0]}")


# =============================================================================
# Step 2: Describe images
# =============================================================================

def describe_image(client, image_path):
    """Call GPT-4o vision with a base64-encoded image."""
    suffix = Path(image_path).suffix.lower()
    mime_map = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
                ".gif": "image/gif", ".webp": "image/webp"}
    mime = mime_map.get(suffix, "image/jpeg")

    with open(image_path, "rb") as f:
        data = base64.standard_b64encode(f.read()).decode("utf-8")

    for attempt in range(3):
        try:
            response = client.chat.completions.create(
                model=VISION_MODEL,
                max_tokens=512,
                messages=[{
                    "role": "user",
                    "content": [
                        {"type": "text", "text": VISION_SYSTEM},
                        {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{data}"}}
                    ]
                }]
            )
            return response.choices[0].message.content.strip()
        except Exception as e:
            if "rate_limit" in str(e).lower() and attempt < 2:
                wait = 30 * (attempt + 1)
                print(f"    Rate limited, waiting {wait}s...")
                time.sleep(wait)
                continue
            print(f"    Vision error: {e}")
            return None
    return None


def run_describe(conn, cur, client):
    print(f"\n{'='*60}")
    print("STEP 2: Describing images with GPT-4o vision")
    print(f"{'='*60}")

    cur.execute("""
        SELECT id, asset_pointer, local_path
        FROM archive.media_assets
        WHERE media_type = 'image'
          AND local_path IS NOT NULL
          AND description IS NULL
        ORDER BY id
    """)
    pending = cur.fetchall()
    print(f"  Images to describe: {len(pending)}")

    count = 0
    errors = 0

    for asset_id, asset_ptr, local_path in pending:
        if not Path(local_path).exists():
            print(f"  [{count+errors+1}] MISSING: {local_path}")
            errors += 1
            continue

        print(f"  [{count+errors+1}/{len(pending)}] {Path(local_path).name[:60]}")
        description = describe_image(client, local_path)

        if description:
            cur.execute("""
                UPDATE archive.media_assets
                SET description = %s, model_used = %s
                WHERE id = %s
            """, (description, VISION_MODEL, asset_id))
            conn.commit()
            count += 1
            print(f"      → {len(description)} chars")
        else:
            errors += 1
            print(f"      → FAILED")

        time.sleep(0.5)

    print(f"\n  Described: {count} | Errors: {errors}")
    cur.execute("SELECT count(*) FROM archive.media_assets WHERE description IS NOT NULL")
    print(f"  Total with descriptions: {cur.fetchone()[0]}")


# =============================================================================
# Step 3: Rebuild affected segments
# =============================================================================

def rebuild_segment_text(conn, cur, client):
    print(f"\n{'='*60}")
    print("STEP 3: Rebuilding segment text for multimodal segments")
    print(f"{'='*60}")

    # Find segments that contain messages with media assets that have descriptions
    cur.execute("""
        SELECT DISTINCT s.id, s.conversation_id, s.start_message, s.end_message, s.topic
        FROM memory.segments s
        JOIN archive.messages m ON m.conversation_id = s.conversation_id
            AND m.message_index BETWEEN s.start_message AND s.end_message
        JOIN archive.media_assets ma ON ma.message_uuid = m.uuid
        WHERE ma.description IS NOT NULL
        ORDER BY s.id
    """)
    segments = cur.fetchall()
    print(f"  Segments with enrichable media: {len(segments)}")

    rebuilt = 0
    errors = 0

    for seg_id, conv_id, start_msg, end_msg, topic in segments:
        # Get all messages in this segment
        cur.execute("""
            SELECT m.uuid, m.sender, m.text, m.content, m.message_index
            FROM archive.messages m
            WHERE m.conversation_id = %s
              AND m.message_index BETWEEN %s AND %s
            ORDER BY m.message_index
        """, (conv_id, start_msg, end_msg))
        messages = cur.fetchall()

        # Get media assets for these messages
        msg_uuids = [m[0] for m in messages]
        cur.execute("""
            SELECT message_uuid, asset_pointer, media_type, description
            FROM archive.media_assets
            WHERE message_uuid = ANY(%s) AND description IS NOT NULL
        """, (msg_uuids,))
        assets = {}
        for msg_uuid, asset_ptr, media_type, desc in cur.fetchall():
            assets.setdefault(msg_uuid, []).append((media_type, desc))

        # Rebuild segment text
        lines = []
        for msg_uuid, sender, text, content, msg_idx in messages:
            label = "John" if sender == "user" else "Sam"
            msg_text = text or ""

            # Append media descriptions
            if msg_uuid in assets:
                for media_type, desc in assets[msg_uuid]:
                    if media_type == "image":
                        msg_text = msg_text.rstrip() + f"\n[Image: {desc}]"
                    elif media_type == "audio" and not msg_text.strip():
                        # Audio-only message — transcription is the content
                        msg_text = f"[Audio transcription: {desc}]"

            if msg_text.strip():
                lines.append(f"{label}: {msg_text}")

        new_segment_text = "\n\n".join(lines)

        if not new_segment_text.strip():
            continue

        cur.execute("""
            UPDATE memory.segments
            SET segment_text = %s
            WHERE id = %s
        """, (new_segment_text, seg_id))
        conn.commit()
        rebuilt += 1

    print(f"\n  Segments rebuilt: {rebuilt} | Errors: {errors}")

    # Now re-abstract and re-embed the rebuilt segments
    print(f"\n  Re-running abstract/embed for {rebuilt} segments...")
    cur.execute("""
        SELECT DISTINCT s.id, s.topic, s.segment_text
        FROM memory.segments s
        JOIN archive.messages m ON m.conversation_id = s.conversation_id
            AND m.message_index BETWEEN s.start_message AND s.end_message
        JOIN archive.media_assets ma ON ma.message_uuid = m.uuid
        WHERE ma.description IS NOT NULL
        ORDER BY s.id
    """)
    enriched_segments = cur.fetchall()

    abs_count = 0
    for seg_id, topic, segment_text in enriched_segments:
        # Delete old abstract + embedding (cascade will remove embedding)
        cur.execute("DELETE FROM memory.abstracts WHERE segment_id = %s", (seg_id,))
        conn.commit()

        # Regenerate abstract
        abstract = generate_abstract(client, segment_text, topic)
        if abstract:
            cur.execute("""
                INSERT INTO memory.abstracts (segment_id, abstract, model_used)
                VALUES (%s, %s, %s)
            """, (seg_id, abstract, CHAT_MODEL))
            conn.commit()
            abs_count += 1

        time.sleep(0.3)

    print(f"  Abstracts regenerated: {abs_count}")

    # Re-embed in batches
    cur.execute("""
        SELECT a.id, a.segment_id, a.abstract
        FROM memory.abstracts a
        WHERE a.segment_id NOT IN (SELECT segment_id FROM memory.embeddings)
        ORDER BY a.id
    """)
    pending_embeds = cur.fetchall()
    print(f"  Segments needing re-embedding: {len(pending_embeds)}")

    EMBED_BATCH = 32
    embed_count = 0
    for i in range(0, len(pending_embeds), EMBED_BATCH):
        batch = pending_embeds[i:i + EMBED_BATCH]
        texts = [row[2] for row in batch]
        try:
            response = client.embeddings.create(
                model=EMBED_MODEL, input=texts, dimensions=EMBED_DIMS)
            embeddings = [item.embedding for item in response.data]
            for (abs_id, seg_id, _), emb in zip(batch, embeddings):
                cur.execute("""
                    INSERT INTO memory.embeddings
                        (abstract_id, segment_id, embedding, model_used, conversation_date)
                    SELECT %s, %s, %s, %s, c.created_at::date
                    FROM memory.segments s
                    JOIN archive.conversations c ON c.id = s.conversation_id
                    WHERE s.id = %s
                """, (abs_id, seg_id, emb, EMBED_MODEL, seg_id))
            conn.commit()
            embed_count += len(batch)
        except Exception as e:
            print(f"    Embedding batch error: {e}")
        time.sleep(0.5)

    print(f"  Embeddings regenerated: {embed_count}")


def generate_abstract(client, segment_text, topic):
    if len(segment_text) > 60000:
        segment_text = segment_text[:60000] + "\n\n[... truncated]"
    prompt = (f"Topic: {topic}\n\nConversation segment:\n\n{segment_text}\n\n"
              f"Write a faithful narrative abstract of this conversation segment.")
    system = """You are creating a narrative abstract of a conversation segment.
Write in third person (John and Sam discussed...). Be concise: 100-300 words.
Capture what was discussed, decided, and concluded. Include key technical details.
Note any images described within [Image: ...] tags in your summary.
Write ONLY the abstract. No preamble."""
    for attempt in range(3):
        try:
            response = client.chat.completions.create(
                model=CHAT_MODEL,
                max_tokens=2048,
                messages=[
                    {"role": "system", "content": system},
                    {"role": "user", "content": prompt},
                ]
            )
            return response.choices[0].message.content.strip()
        except Exception as e:
            if "rate_limit" in str(e).lower() and attempt < 2:
                time.sleep(30 * (attempt + 1))
                continue
            print(f"    Abstract error: {e}")
            return None
    return None


# =============================================================================
# Main
# =============================================================================

def main():
    parser = argparse.ArgumentParser(description="Enrich Sam's chronicle with multimodal content")
    parser.add_argument("--step", choices=["inventory", "describe", "rebuild", "all"],
                        default="all")
    parser.add_argument("--limit", type=int, default=0, help="Limit images to describe")
    args = parser.parse_args()

    print("Sam Chronicle — Multimodal Enrichment")
    print(f"DB: {DB_CONFIG['host']}:{DB_CONFIG['port']}/{DB_CONFIG['dbname']}")
    print(f"Export dir: {EXPORT_DIR}")

    if not EXPORT_DIR.exists():
        print(f"ERROR: Export directory not found: {EXPORT_DIR}")
        sys.exit(1)

    conn = get_connection()
    cur = conn.cursor()
    client = get_openai()

    if args.step in ("inventory", "all"):
        run_inventory(conn, cur)

    if args.step in ("describe", "all"):
        run_describe(conn, cur, client)

    if args.step in ("rebuild", "all"):
        rebuild_segment_text(conn, cur, client)

    print(f"\n{'='*60}")
    print("ENRICHMENT SUMMARY")
    print(f"{'='*60}")
    cur.execute("SELECT count(*) FROM archive.media_assets WHERE media_type='image'")
    print(f"  Image assets:         {cur.fetchone()[0]}")
    cur.execute("SELECT count(*) FROM archive.media_assets WHERE description IS NOT NULL")
    print(f"  With descriptions:    {cur.fetchone()[0]}")
    cur.execute("SELECT count(*) FROM archive.media_assets WHERE media_type='audio'")
    print(f"  Audio assets:         {cur.fetchone()[0]}")
    cur.execute("SELECT count(*) FROM memory.segments")
    print(f"  Total segments:       {cur.fetchone()[0]}")
    cur.execute("SELECT count(*) FROM memory.embeddings")
    print(f"  Total embeddings:     {cur.fetchone()[0]}")
    print(f"{'='*60}")

    cur.close()
    conn.close()


if __name__ == "__main__":
    main()
