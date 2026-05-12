#!/usr/bin/env python3
"""
Sam Chronicle — Segmentation Pipeline (OpenAI variant)
=======================================================
Identical to segment_conversations.py but uses the OpenAI SDK
instead of Anthropic. For use with the 'sam' database.

Usage:
    python3 segment_conversations_openai.py [--limit N] [--conversation UUID]

Environment:
    DB_HOST, DB_PORT, DB_NAME, DB_USER — database connection
    POSTGRES_PASSWORD — database password
    OPENAI_API_KEY — for GPT-5 mini calls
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

MODEL = "openai/gpt-4o-mini"
MAX_TOKENS = 4096
MAX_CONTEXT_CHARS = 80000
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


def call_model(client, system, user_prompt, max_tokens=MAX_TOKENS):
    """Unified OpenAI chat call with retry on rate limit."""
    for attempt in range(3):
        try:
            response = client.chat.completions.create(
                model=MODEL,
                max_tokens=max_tokens,
                messages=[
                    {"role": "system", "content": system},
                    {"role": "user", "content": user_prompt},
                ]
            )
            return response.choices[0].message.content.strip()
        except Exception as e:
            if "rate_limit" in str(e).lower() and attempt < 2:
                wait = 30 * (attempt + 1)
                print(f"    Rate limited, waiting {wait}s...")
                time.sleep(wait)
                continue
            print(f"    API error: {e}")
            return None
    return None


# =============================================================================
# Segmentation prompt (identical to Claude version)
# =============================================================================

SEGMENTATION_PROMPT = """You are analyzing a conversation between a human ({name}) and an AI assistant to identify distinct topic segments.

A topic segment is a coherent block of messages about the same subject. Topic shifts happen when:
- The conversation moves to a clearly different subject
- A new task or question is introduced that isn't a follow-up to the current topic
- The discussion pivots from one domain to another

Do NOT create segments for:
- Brief greetings or sign-offs (fold these into the adjacent segment)
- Minor tangents that return to the main topic within 1-2 messages
- Clarifying questions about the current topic

For each segment, provide:
1. A concise topic label (3-8 words)
2. The start message index (0-based, inclusive)
3. The end message index (0-based, inclusive)

A conversation with a single sustained topic should produce exactly one segment.
Short conversations (under 6 messages) should almost always be one segment.

Respond ONLY with valid JSON in this exact format:
```json
{
  "segments": [
    {"topic": "Topic label here", "start": 0, "end": 5},
    {"topic": "Another topic", "start": 6, "end": 12}
  ]
}
```

Rules:
- Segments must be contiguous — no gaps, no overlaps
- First segment must start at 0
- Last segment must end at the last message index
- Every message must belong to exactly one segment"""


VERIFY_SYSTEM = """You are verifying the identity of a conversation participant.
You will be shown a sample of messages from a conversation. Based on contextual
clues (name mentions, age references, topics discussed, speech patterns, personal
details, relationships mentioned), identify who the non-AI participant is.

Return ONLY valid JSON:
```json
{
  "identified_name": "the name you believe this person is, or 'unknown'",
  "confidence": 0.0-1.0,
  "evidence": ["brief reason 1", "brief reason 2"]
}
```

If there is genuinely no way to identify the person from the text, return
"unknown" with low confidence. Do not guess without evidence."""


def format_conversation(messages, participant_name="John"):
    lines = []
    total_chars = 0
    for msg in messages:
        sender = msg["sender"] or "unknown"
        text = msg["text"] or ""
        idx = msg["message_index"]
        label = participant_name if sender == "user" else "Sam"
        line = f"[{idx}] {label}: {text}"
        if total_chars + len(line) > MAX_CONTEXT_CHARS:
            lines.append(f"\n[... conversation truncated at message {idx-1}, "
                        f"total messages: {messages[-1]['message_index'] + 1}]")
            break
        lines.append(line)
        total_chars += len(line)
    return "\n\n".join(lines)


def verify_participant(client, messages, expected_name):
    sample_size = min(8, len(messages))
    if len(messages) <= sample_size:
        sample = messages
    else:
        step = len(messages) // sample_size
        sample = [messages[i * step] for i in range(sample_size)]

    lines = []
    for msg in sample:
        role = "Participant" if msg["sender"] == "user" else "AI"
        text = (msg["text"] or "")[:300]
        if text.strip():
            lines.append(f"{role}: {text}")

    prompt = "Here is a sample of messages from a conversation:\n\n"
    prompt += "\n\n".join(lines)
    prompt += "\n\nWho is the non-AI participant? Identify them from contextual clues."

    try:
        text = call_model(client, VERIFY_SYSTEM, prompt, max_tokens=512)
        if not text:
            return True, "error", 0.0, []

        if "```json" in text:
            text = text.split("```json")[1].split("```")[0].strip()
        elif "```" in text:
            text = text.split("```")[1].split("```")[0].strip()

        result = json.loads(text)
        identified = result.get("identified_name", "unknown")
        confidence = result.get("confidence", 0.0)
        evidence = result.get("evidence", [])

        expected_lower = expected_name.lower()
        identified_lower = identified.lower()

        is_system_username = (
            " " not in identified
            and identified_lower not in ("unknown", "error")
            and identified_lower.replace("_", "").replace("-", "").isalnum()
            and len(identified) <= 20
        )

        match = (
            expected_lower in identified_lower
            or identified_lower in expected_lower
            or identified_lower == "unknown"
            or is_system_username
        )

        return match, identified, confidence, evidence

    except Exception as e:
        return True, "error", 0.0, [str(e)]


def segment_conversation(client, conv_id, conv_name, messages, participant_name="John"):
    if not messages:
        return []

    last_idx = messages[-1]["message_index"]
    formatted = format_conversation(messages, participant_name)

    prompt = (f'Here is the conversation titled "{conv_name}" with {len(messages)} messages '
              f"(indices 0-{last_idx}):\n\n{formatted}\n\n"
              f"Identify the distinct topic segments in this conversation.")

    system = SEGMENTATION_PROMPT.replace("{name}", participant_name)
    text = call_model(client, system, prompt)

    if text is None:
        return None

    try:
        if "```json" in text:
            text = text.split("```json")[1].split("```")[0].strip()
        elif "```" in text:
            text = text.split("```")[1].split("```")[0].strip()

        result = json.loads(text)
        segments = result.get("segments", [])

        if not segments:
            return [{"topic": conv_name or "General discussion", "start": 0, "end": last_idx}]

        segments.sort(key=lambda s: s["start"])
        if segments[0]["start"] != 0:
            segments[0]["start"] = 0
        if segments[-1]["end"] != last_idx:
            segments[-1]["end"] = last_idx

        return segments

    except json.JSONDecodeError as e:
        print(f"    JSON parse error: {e}")
        return [{"topic": conv_name or "General discussion", "start": 0, "end": last_idx}]
    except Exception as e:
        print(f"    Error: {e}")
        return None


def extract_segment_text(messages, start_idx, end_idx, participant_name="John"):
    lines = []
    for msg in messages:
        if start_idx <= msg["message_index"] <= end_idx:
            sender = participant_name if msg["sender"] == "user" else "Sam"
            text = msg["text"] or ""
            if text.strip():
                lines.append(f"{sender}: {text}")
    return "\n\n".join(lines)


# =============================================================================
# Main
# =============================================================================

def main():
    parser = argparse.ArgumentParser(description="Segment Sam's conversations into topics")
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--conversation", type=str)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    conn = get_connection()
    cur = conn.cursor()
    client = get_openai()

    # Get owner name from DB
    cur.execute("SELECT name FROM identity.owner WHERE id = 1")
    row = cur.fetchone()
    owner_name = row[0] if row else "Sam"

    if args.conversation:
        cur.execute("""
            SELECT c.id, c.uuid, c.name, c.message_count, 'John' AS participant_name
            FROM archive.conversations c WHERE c.uuid = %s
        """, (args.conversation,))
    else:
        cur.execute("""
            SELECT c.id, c.uuid, c.name, c.message_count, 'John' AS participant_name
            FROM archive.conversations c
            WHERE c.id NOT IN (
                SELECT DISTINCT conversation_id FROM memory.segments
            )
            ORDER BY c.created_at ASC
        """)

    conversations = cur.fetchall()
    total = len(conversations)
    if args.limit > 0:
        conversations = conversations[:args.limit]

    print(f"Conversations to segment: {len(conversations)} (of {total} unsegmented)")
    if args.dry_run:
        for cid, uuid, name, msg_count, *_ in conversations:
            print(f"  [{cid}] {name} ({msg_count} msgs)")
        return

    processed = 0
    segment_total = 0
    errors = 0

    for row in conversations:
        cid, uuid, name, msg_count, participant_name = row
        print(f"\n[{processed+1}/{len(conversations)}] {name} ({msg_count} msgs)")

        cur.execute("""
            SELECT id, uuid, sender, text, message_index
            FROM archive.messages
            WHERE conversation_id = %s
            ORDER BY message_index ASC
        """, (cid,))
        messages = [
            {"id": r[0], "uuid": r[1], "sender": r[2], "text": r[3], "message_index": r[4]}
            for r in cur.fetchall()
        ]

        if not messages:
            print("  No messages, skipping")
            continue

        match, identified, conf, evidence = verify_participant(client, messages, participant_name)
        if not match:
            print(f"  ⚠ IDENTITY MISMATCH: expected '{participant_name}', "
                  f"identified '{identified}' (conf={conf:.2f})")
            print(f"    Evidence: {'; '.join(evidence[:3])}")
            print(f"    SKIPPING — flag for manual review")
            errors += 1
            continue
        elif identified not in ("error", "unknown"):
            print(f"  ✓ Identity confirmed: {identified} (conf={conf:.2f})")

        if len(messages) <= 4:
            segments = [{"topic": name or "Brief exchange",
                        "start": 0, "end": messages[-1]["message_index"]}]
            print("  Short conversation — auto-segmented as single topic")
        else:
            segments = segment_conversation(client, cid, name, messages, participant_name)

        if segments is None:
            errors += 1
            print("  FAILED — skipping")
            continue

        for idx, seg in enumerate(segments):
            segment_text = extract_segment_text(
                messages, seg["start"], seg["end"], participant_name)
            cur.execute("""
                INSERT INTO memory.segments
                    (conversation_id, segment_index, start_message, end_message,
                     topic, segment_text, model_used)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (conversation_id, segment_index) DO NOTHING
            """, (cid, idx, seg["start"], seg["end"],
                  seg["topic"], segment_text, MODEL))

        conn.commit()
        segment_total += len(segments)
        processed += 1
        print(f"  → {len(segments)} segment(s): {', '.join(s['topic'] for s in segments)}")

        if len(messages) > 4:
            time.sleep(2)

    print("\n" + "=" * 60)
    print(f"SEGMENTATION COMPLETE")
    print("=" * 60)
    print(f"  Processed:  {processed}")
    print(f"  Segments:   {segment_total}")
    print(f"  Errors:     {errors}")
    cur.execute("SELECT COUNT(*) FROM memory.segments")
    print(f"  Total DB:   {cur.fetchone()[0]}")
    print("=" * 60)
    print("\nNext step: python3 abstract_and_embed_openai.py")

    cur.close()
    conn.close()


if __name__ == "__main__":
    main()
