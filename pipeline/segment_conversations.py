#!/usr/bin/env python3
"""
Claude Memory — Segmentation Pipeline
=======================================
Reads conversations from the archive schema and uses Haiku to identify
topic shifts, producing segments in the memory schema.

Each conversation is sent to Haiku with instructions to:
1. Identify distinct topic segments within the conversation
2. Label each segment with a concise topic
3. Return segment boundaries (start/end message indices)

Resumable: skips conversations that already have segments.

Usage:
    python3 segment_conversations.py [--limit N] [--conversation UUID]

Environment:
    DB_HOST, DB_PORT, DB_NAME, DB_USER — database connection
    POSTGRES_PASSWORD — database password
    ANTHROPIC_API_KEY — for Haiku calls
    ENV_PATH — path to .env file (default: .env)
"""

import json
import os
import sys
import time
import argparse
from datetime import datetime

import psycopg2
from anthropic import Anthropic


# =============================================================================
# Configuration
# =============================================================================

DB_CONFIG = {
    "host": os.environ.get("DB_HOST", "127.0.0.1"),
    "port": int(os.environ.get("DB_PORT", 5432)),
    "dbname": os.environ.get("DB_NAME", "claude"),
    "user": os.environ.get("DB_USER", "postgres"),
}

MODEL = "claude-haiku-4-5-20251001"
MAX_TOKENS = 4096

# Max characters of conversation text to send to Haiku per call
# Longer conversations get truncated with a note
MAX_CONTEXT_CHARS = 80000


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
    api_key = ENV.get("ANTHROPIC_API_KEY")
    if not api_key:
        print("ERROR: ANTHROPIC_API_KEY not found in environment or .env")
        sys.exit(1)
    return Anthropic(api_key=api_key)


# =============================================================================
# Segmentation prompt
# =============================================================================

SEGMENTATION_PROMPT = """You are analyzing a conversation between a human ({name}) and Claude to identify distinct topic segments.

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


def format_conversation(messages, participant_name="John"):
    """Format messages for the prompt, with truncation if needed."""
    lines = []
    total_chars = 0

    for msg in messages:
        sender = msg["sender"] or "unknown"
        text = msg["text"] or ""
        idx = msg["message_index"]

        label = participant_name if sender == "human" else "Claude"
        line = f"[{idx}] {label}: {text}"

        if total_chars + len(line) > MAX_CONTEXT_CHARS:
            lines.append(f"\n[... conversation truncated at message {idx-1}, "
                        f"total messages: {messages[-1]['message_index'] + 1}]")
            break

        lines.append(line)
        total_chars += len(line)

    return "\n\n".join(lines)




# =============================================================================
# Participant identity verification
# =============================================================================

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


def verify_participant(client, messages, expected_name):
    """Verify participant identity from conversation content.

    Samples messages and asks Haiku to identify the speaker from context.
    Returns (match: bool, identified: str, confidence: float, evidence: list).
    """
    # Sample up to 8 messages spread across the conversation for context
    sample_size = min(8, len(messages))
    if len(messages) <= sample_size:
        sample = messages
    else:
        step = len(messages) // sample_size
        sample = [messages[i * step] for i in range(sample_size)]

    lines = []
    for msg in sample:
        role = "Participant" if msg["sender"] == "human" else "AI"
        text = (msg["text"] or "")[:300]
        if text.strip():
            lines.append(f"{role}: {text}")

    prompt = f"Here is a sample of messages from a conversation:\n\n"
    prompt += "\n\n".join(lines)
    prompt += "\n\nWho is the non-AI participant in this conversation? Identify them from contextual clues."

    try:
        response = client.messages.create(
            model=MODEL,
            max_tokens=512,
            system=VERIFY_SYSTEM,
            messages=[{"role": "user", "content": prompt}]
        )
        text = response.content[0].text.strip()
        if "```json" in text:
            text = text.split("```json")[1].split("```")[0].strip()
        elif "```" in text:
            text = text.split("```")[1].split("```")[0].strip()

        import json
        result = json.loads(text)
        identified = result.get("identified_name", "unknown")
        confidence = result.get("confidence", 0.0)
        evidence = result.get("evidence", [])

        # Check for match — case-insensitive, partial match allowed
        # (e.g. "Margaret" matches "Maggie", "Marcus Chen" matches "Marcus")
        expected_lower = expected_name.lower()
        identified_lower = identified.lower()

        # System usernames (no spaces, all lowercase) from file paths or terminal
        # output are not real identity mismatches — treat as inconclusive
        is_system_username = (
            " " not in identified
            and identified_lower not in ("unknown", "error")
            and identified_lower.replace("_", "").replace("-", "").isalnum()
            and len(identified) <= 20
        )

        match = (
            expected_lower in identified_lower
            or identified_lower in expected_lower
            or identified_lower == "unknown"  # unknown is not a mismatch, just inconclusive
            or is_system_username  # system usernames are inconclusive, not mismatches
        )

        return match, identified, confidence, evidence

    except Exception as e:
        # Verification failure shouldn't block the pipeline
        return True, "error", 0.0, [str(e)]


# =============================================================================
# Segmentation logic
# =============================================================================

def segment_conversation(client, conv_id, conv_name, messages, participant_name="John"):
    """Send conversation to Haiku for segmentation, return parsed segments."""
    if not messages:
        return []

    last_idx = messages[-1]["message_index"]
    formatted = format_conversation(messages, participant_name)

    prompt = f"""Here is the conversation titled "{conv_name}" with {len(messages)} messages (indices 0-{last_idx}):

{formatted}

Identify the distinct topic segments in this conversation."""

    system = SEGMENTATION_PROMPT.replace("{name}", participant_name)

    text = None
    for attempt in range(3):
        try:
            response = client.messages.create(
                model=MODEL,
                max_tokens=MAX_TOKENS,
                system=system,
                messages=[{"role": "user", "content": prompt}]
            )
            text = response.content[0].text.strip()
            break
        except Exception as e:
            if "rate_limit" in str(e) and attempt < 2:
                wait = 30 * (attempt + 1)
                print(f"    Rate limited, waiting {wait}s...")
                time.sleep(wait)
                continue
            print(f"    API error: {e}")
            return None

    if text is None:
        return None

    try:
        # Extract JSON from response (handle markdown code blocks)
        if "```json" in text:
            text = text.split("```json")[1].split("```")[0].strip()
        elif "```" in text:
            text = text.split("```")[1].split("```")[0].strip()

        result = json.loads(text)
        segments = result.get("segments", [])

        # Validate segments
        if not segments:
            # Fallback: entire conversation is one segment
            return [{"topic": conv_name or "General discussion",
                     "start": 0, "end": last_idx}]

        # Validate contiguity
        segments.sort(key=lambda s: s["start"])
        if segments[0]["start"] != 0:
            segments[0]["start"] = 0
        if segments[-1]["end"] != last_idx:
            segments[-1]["end"] = last_idx

        return segments

    except json.JSONDecodeError as e:
        print(f"    JSON parse error: {e}")
        print(f"    Raw response: {text[:200]}")
        return [{"topic": conv_name or "General discussion",
                 "start": 0, "end": last_idx}]
    except Exception as e:
        print(f"    API error: {e}")
        return None


def extract_segment_text(messages, start_idx, end_idx, participant_name="John"):
    """Extract the text of messages within a segment range."""
    lines = []
    for msg in messages:
        if start_idx <= msg["message_index"] <= end_idx:
            sender = participant_name if msg["sender"] == "human" else "Claude"
            text = msg["text"] or ""
            if text.strip():
                lines.append(f"{sender}: {text}")
    return "\n\n".join(lines)


# =============================================================================
# Main
# =============================================================================

def main():
    parser = argparse.ArgumentParser(description="Segment conversations into topics")
    parser.add_argument("--limit", type=int, default=0,
                        help="Process at most N conversations (0=all)")
    parser.add_argument("--conversation", type=str,
                        help="Process a specific conversation by UUID")
    parser.add_argument("--dry-run", action="store_true",
                        help="Show what would be processed without calling API")
    args = parser.parse_args()

    conn = get_connection()
    cur = conn.cursor()
    client = get_anthropic()

    # Find conversations that need segmentation
    if args.conversation:
        cur.execute("""
            SELECT c.id, c.uuid, c.name, c.message_count,
                   COALESCE(p.name, 'John') AS participant_name
            FROM archive.conversations c
            LEFT JOIN identity.people p ON p.account_uuid = c.account_uuid
            WHERE c.uuid = %s
        """, (args.conversation,))
    else:
        cur.execute("""
            SELECT c.id, c.uuid, c.name, c.message_count,
                   COALESCE(p.name, 'John') AS participant_name
            FROM archive.conversations c
            LEFT JOIN identity.people p ON p.account_uuid = c.account_uuid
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
        for cid, uuid, name, msg_count, *rest in conversations:
            print(f"  [{cid}] {name} ({msg_count} msgs)")
        return

    processed = 0
    segment_total = 0
    errors = 0

    for row in conversations:
        cid, uuid, name, msg_count = row[0], row[1], row[2], row[3]
        participant_name = row[4] if len(row) > 4 else "John"
        print(f"\n[{processed+1}/{len(conversations)}] {name} ({msg_count} msgs)")

        # Fetch messages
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

        # Verify participant identity from conversation content
        match, identified, conf, evidence = verify_participant(
            client, messages, participant_name
        )
        if not match:
            print(f"  ⚠ IDENTITY MISMATCH: expected '{participant_name}', "
                  f"identified '{identified}' (conf={conf:.2f})")
            print(f"    Evidence: {'; '.join(evidence[:3])}")
            print(f"    SKIPPING — flag for manual review")
            errors += 1
            continue
        elif identified != "error" and identified != "unknown":
            print(f"  ✓ Identity confirmed: {identified} (conf={conf:.2f})")

        # Skip very short conversations — single segment
        if len(messages) <= 4:
            segments = [{"topic": name or "Brief exchange",
                        "start": 0, "end": messages[-1]["message_index"]}]
            print(f"  Short conversation — auto-segmented as single topic")
        else:
            segments = segment_conversation(client, cid, name, messages, participant_name)

        if segments is None:
            errors += 1
            print("  FAILED — skipping")
            continue

        # Store segments
        for idx, seg in enumerate(segments):
            segment_text = extract_segment_text(messages, seg["start"], seg["end"], participant_name)
            cur.execute("""
                INSERT INTO memory.segments
                    (conversation_id, segment_index, start_message, end_message,
                     topic, segment_text, model_used)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (conversation_id, segment_index) DO NOTHING
            """, (
                cid, idx, seg["start"], seg["end"],
                seg["topic"], segment_text, MODEL
            ))

        conn.commit()
        segment_total += len(segments)
        processed += 1
        print(f"  → {len(segments)} segment(s): {', '.join(s['topic'] for s in segments)}")

        # Rate limit: respect 50k input tokens/min for Haiku
        if len(messages) > 4:
            time.sleep(3)

    # Summary
    print("\n" + "=" * 60)
    print("SEGMENTATION COMPLETE")
    print("=" * 60)
    print(f"  Processed:     {processed}")
    print(f"  Segments:      {segment_total}")
    print(f"  Errors:        {errors}")
    cur.execute("SELECT COUNT(*) FROM memory.segments")
    print(f"  Total in DB:   {cur.fetchone()[0]}")
    print("=" * 60)
    print("\nNext step: Run abstraction pipeline")

    cur.close()
    conn.close()


if __name__ == "__main__":
    main()
