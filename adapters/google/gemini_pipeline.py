#!/usr/bin/env python3
"""
Gemini Chronicle Pipeline
=========================
Processes Gemini's archive into structured memory:

  1. Segmentation    — Haiku identifies topic segments in each conversation
  2. Abstraction     — Haiku writes a narrative abstract for each segment
  3. Embeddings      — gemini-embedding-2-preview embeds each abstract (1024 dims)
  4. Keywords        — Haiku extracts keywords from each abstract

Resumable: every step skips already-processed records.

Usage:
    python3 gemini_pipeline.py [--step segment|abstract|embed|keywords|all]
                               [--limit N] [--dry-run]

Environment (loaded from ENV_PATH or ~/chronicle-pipeline.env):
    POSTGRES_PASSWORD, ANTHROPIC_API_KEY, GOOGLE_API_KEY
"""

import json
import os
import sys
import time
import argparse
from datetime import datetime

import psycopg2
from psycopg2.extras import execute_values
from anthropic import Anthropic
from google import genai
from google.genai import types as genai_types


# =============================================================================
# Configuration
# =============================================================================

ENV_PATH     = os.path.expanduser("~/chronicle-pipeline.env")
DB_CONFIG    = {"host": "127.0.0.1", "port": 5432, "dbname": "gemini", "user": "postgres"}
HAIKU_MODEL  = "claude-haiku-4-5-20251001"
EMBED_MODEL  = "gemini-embedding-2-preview"
EMBED_DIMS   = 1024
EMBED_TASK   = "RETRIEVAL_DOCUMENT"
MAX_TOKENS   = 4096
EMBED_BATCH  = 5       # Free tier: 100 items/min; 5 per call + 3s sleep ≈ 80/min
MAX_CONTEXT  = 80_000  # chars before truncating conversation for segmentation


# =============================================================================
# Bootstrap
# =============================================================================

def load_env():
    env = {}
    path = os.environ.get("ENV_PATH", ENV_PATH)
    try:
        with open(path) as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, _, v = line.partition("=")
                    env[k.strip()] = v.strip()
    except FileNotFoundError:
        pass
    for k in ("POSTGRES_PASSWORD", "ANTHROPIC_API_KEY", "GOOGLE_API_KEY"):
        if k in os.environ:
            env[k] = os.environ[k]
    return env

ENV = load_env()


def get_db():
    cfg = dict(DB_CONFIG)
    cfg["password"] = ENV.get("POSTGRES_PASSWORD", "")
    return psycopg2.connect(**cfg)


def get_haiku():
    key = ENV.get("ANTHROPIC_API_KEY")
    if not key:
        sys.exit("ERROR: ANTHROPIC_API_KEY not set")
    return Anthropic(api_key=key)


def get_gemini():
    key = ENV.get("GOOGLE_API_KEY")
    if not key:
        sys.exit("ERROR: GOOGLE_API_KEY not set")
    return genai.Client(api_key=key)


# =============================================================================
# Step 1 — Segmentation
# =============================================================================

SEG_SYSTEM = """You are analyzing a conversation between a human (John) and Gemini to identify distinct topic segments.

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

Respond ONLY with valid JSON:
```json
{"segments": [{"topic": "Topic label here", "start": 0, "end": 5}]}
```

Rules:
- Segments must be contiguous — no gaps, no overlaps
- First segment must start at 0, last must end at the final message index
- Every message must belong to exactly one segment"""


def _format_conv(messages):
    lines = []
    total = 0
    for msg in messages:
        label = "John" if msg["sender"] == "human" else "Gemini"
        line = f"[{msg['message_index']}] {label}: {msg['text'] or ''}"
        if total + len(line) > MAX_CONTEXT:
            lines.append(f"\n[... truncated at message {msg['message_index']-1}]")
            break
        lines.append(line)
        total += len(line)
    return "\n\n".join(lines)


def _parse_segments(text, last_idx, fallback_name):
    try:
        if "```json" in text:
            text = text.split("```json")[1].split("```")[0].strip()
        elif "```" in text:
            text = text.split("```")[1].split("```")[0].strip()
        result = json.loads(text)
        segs = result.get("segments", [])
        if not segs:
            raise ValueError("empty")
        segs.sort(key=lambda s: s["start"])
        segs[0]["start"] = 0
        segs[-1]["end"] = last_idx
        return segs
    except Exception:
        return [{"topic": fallback_name or "General discussion", "start": 0, "end": last_idx}]


def run_segmentation(conn, cur, haiku, limit=0, dry_run=False):
    print(f"\n{'='*60}\nSTEP 1: Segmentation\n{'='*60}")

    cur.execute("""
        SELECT c.id, c.name, c.message_count
        FROM archive.conversations c
        WHERE c.id NOT IN (SELECT DISTINCT conversation_id FROM memory.segments)
        ORDER BY c.created_at
    """)
    rows = cur.fetchall()
    if limit:
        rows = rows[:limit]
    print(f"Conversations to segment: {len(rows)}")

    processed = seg_total = errors = 0

    for conv_id, name, msg_count in rows:
        print(f"\n  [{processed+1}/{len(rows)}] {name[:70]} ({msg_count} msgs)")

        cur.execute("""
            SELECT id, sender, text, message_index
            FROM archive.messages WHERE conversation_id = %s
            ORDER BY message_index
        """, (conv_id,))
        messages = [
            {"id": r[0], "sender": r[1], "text": r[2], "message_index": r[3]}
            for r in cur.fetchall()
        ]

        if not messages:
            print("    No messages, skipping")
            continue

        last_idx = messages[-1]["message_index"]

        # Short conversations → single segment, no API call
        if len(messages) <= 4:
            segs = [{"topic": name or "Brief exchange", "start": 0, "end": last_idx}]
            print(f"    Short — auto single segment")
        else:
            prompt = (f'Conversation "{name}" ({len(messages)} messages, indices 0-{last_idx}):\n\n'
                      f'{_format_conv(messages)}\n\nIdentify topic segments.')
            try:
                resp = haiku.messages.create(
                    model=HAIKU_MODEL, max_tokens=MAX_TOKENS,
                    system=SEG_SYSTEM,
                    messages=[{"role": "user", "content": prompt}]
                )
                segs = _parse_segments(resp.content[0].text, last_idx, name)
            except Exception as e:
                print(f"    ERROR: {e}")
                errors += 1
                continue

        print(f"    → {len(segs)} segment(s): {' | '.join(s['topic'] for s in segs)}")

        if not dry_run:
            for idx, seg in enumerate(segs):
                # Build segment text
                lines = []
                for msg in messages:
                    if seg["start"] <= msg["message_index"] <= seg["end"]:
                        label = "John" if msg["sender"] == "human" else "Gemini"
                        t = (msg["text"] or "").strip()
                        if t:
                            lines.append(f"{label}: {t}")
                seg_text = "\n\n".join(lines)

                cur.execute("""
                    INSERT INTO memory.segments
                        (conversation_id, segment_index, start_message, end_message,
                         topic, segment_text, model_used)
                    VALUES (%s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (conversation_id, segment_index) DO NOTHING
                """, (conv_id, idx, seg["start"], seg["end"],
                      seg["topic"], seg_text, HAIKU_MODEL))
            conn.commit()

        seg_total += len(segs)
        processed += 1
        if len(messages) > 4:
            time.sleep(2)

    print(f"\n  Done: {processed} conversations, {seg_total} segments, {errors} errors")


# =============================================================================
# Step 2 — Abstraction
# =============================================================================

ABSTRACT_SYSTEM = """You are creating a narrative abstract of a conversation segment between John and Gemini.

Your abstract should:
- Faithfully capture what was discussed, decided, and concluded
- Preserve key technical details, names, and specific decisions
- Be written as a self-contained summary readable without the original conversation
- Be written in third person ("John and Gemini discussed...")
- Note any unresolved questions or open items
- Be concise: 100-300 words depending on segment complexity

Do NOT add interpretation beyond what was stated. Exclude greetings and filler.
Write ONLY the abstract text. No preamble, no formatting."""


def run_abstraction(conn, cur, haiku, limit=0, dry_run=False):
    print(f"\n{'='*60}\nSTEP 2: Abstraction\n{'='*60}")

    cur.execute("""
        SELECT s.id, s.topic, s.segment_text
        FROM memory.segments s
        WHERE s.id NOT IN (SELECT segment_id FROM memory.abstracts)
        ORDER BY s.id
    """)
    rows = cur.fetchall()
    if limit:
        rows = rows[:limit]
    print(f"Segments to abstract: {len(rows)}")

    count = errors = 0
    for seg_id, topic, seg_text in rows:
        if len(seg_text or "") > 60_000:
            seg_text = seg_text[:60_000] + "\n\n[... truncated]"

        print(f"  [{count+1}/{len(rows)}] Seg {seg_id}: {topic[:60]}")
        abstract = None
        for attempt in range(3):
            try:
                resp = haiku.messages.create(
                    model=HAIKU_MODEL, max_tokens=2048,
                    system=ABSTRACT_SYSTEM,
                    messages=[{"role": "user", "content":
                        f"Topic: {topic}\n\nConversation segment:\n\n{seg_text}\n\nWrite the abstract."}]
                )
                abstract = resp.content[0].text.strip()
                break
            except Exception as e:
                msg = str(e)
                if ("rate_limit" in msg or "529" in msg or "overloaded" in msg) and attempt < 2:
                    wait = 30 * (attempt + 1)
                    print(f"    Rate limited, waiting {wait}s...")
                    time.sleep(wait)
                else:
                    print(f"    ERROR: {e}")
                    errors += 1
                    break
        if abstract:
            if not dry_run:
                cur.execute("""
                    INSERT INTO memory.abstracts (segment_id, abstract, model_used)
                    VALUES (%s, %s, %s)
                """, (seg_id, abstract, HAIKU_MODEL))
                conn.commit()
            print(f"    → {len(abstract)} chars")
            count += 1
        time.sleep(0.5)

    print(f"\n  Done: {count} abstracts, {errors} errors")


# =============================================================================
# Step 3 — Embeddings (gemini-embedding-2-preview)
# =============================================================================

def run_embeddings(conn, cur, gemini_client, limit=0, dry_run=False):
    print(f"\n{'='*60}\nSTEP 3: Embeddings ({EMBED_MODEL} @ {EMBED_DIMS} dims)\n{'='*60}")

    cur.execute("""
        SELECT a.id, a.segment_id, a.abstract
        FROM memory.abstracts a
        WHERE a.segment_id NOT IN (SELECT segment_id FROM memory.embeddings)
        ORDER BY a.id
    """)
    rows = cur.fetchall()
    if limit:
        rows = rows[:limit]
    print(f"Abstracts to embed: {len(rows)}")

    count = errors = 0
    for i in range(0, len(rows), EMBED_BATCH):
        batch = rows[i:i + EMBED_BATCH]
        texts = [r[2] for r in batch]
        batch_num = i // EMBED_BATCH + 1
        total_batches = (len(rows) + EMBED_BATCH - 1) // EMBED_BATCH

        print(f"  Batch {batch_num}/{total_batches} ({len(batch)} abstracts)...", end=" ", flush=True)

        success = False
        for attempt in range(5):
            try:
                result = gemini_client.models.embed_content(
                    model=EMBED_MODEL,
                    contents=texts,
                    config=genai_types.EmbedContentConfig(
                        task_type=EMBED_TASK,
                        output_dimensionality=EMBED_DIMS,
                    )
                )
                embeddings = [e.values for e in result.embeddings]

                if not dry_run:
                    for (abstract_id, segment_id, _), emb in zip(batch, embeddings):
                        cur.execute("""
                            INSERT INTO memory.embeddings
                                (abstract_id, segment_id, embedding, model_used)
                            VALUES (%s, %s, %s, %s)
                        """, (abstract_id, segment_id, emb, EMBED_MODEL))
                    conn.commit()
                count += len(batch)
                print(f"ok")
                success = True
                break
            except Exception as e:
                msg = str(e)
                if "429" in msg or "RESOURCE_EXHAUSTED" in msg:
                    # Parse retry delay from error if available
                    import re as _re
                    m = _re.search(r"retryDelay.*?(\d+)s", msg)
                    wait = max(int(m.group(1)) + 2, 65) if m else 65
                    print(f"\n    Rate limited, waiting {wait}s (attempt {attempt+1}/5)...", end=" ", flush=True)
                    time.sleep(wait)
                else:
                    print(f"\n    ERROR: {e}")
                    errors += len(batch)
                    break

        if not success and "429" not in str(errors):
            errors += len(batch)
        time.sleep(3)  # 5 items × 20 batches/min × 3s = safely under 100 req/min

    print(f"\n  Done: {count} embeddings, {errors} errors")


# =============================================================================
# Step 4 — Keywords
# =============================================================================

KEYWORDS_SYSTEM = """Extract 5-15 keywords from this conversation segment abstract.
Include: technical terms, project names, proper nouns, key concepts, action/decision types.

Return ONLY valid JSON:
```json
{"keywords": [{"keyword": "term", "relevance": 0.9}, ...]}
```
Relevance is 0.0-1.0."""


def run_keywords(conn, cur, haiku, limit=0, dry_run=False):
    print(f"\n{'='*60}\nSTEP 4: Keywords\n{'='*60}")

    cur.execute("""
        SELECT s.id, s.topic, a.abstract
        FROM memory.segments s
        JOIN memory.abstracts a ON a.segment_id = s.id
        WHERE s.id NOT IN (SELECT DISTINCT segment_id FROM memory.keywords)
        ORDER BY s.id
    """)
    rows = cur.fetchall()
    if limit:
        rows = rows[:limit]
    print(f"Segments to keyword: {len(rows)}")

    count = errors = 0
    for seg_id, topic, abstract in rows:
        print(f"  [{count+1}/{len(rows)}] Seg {seg_id}: {topic[:60]}")
        keywords = None
        for attempt in range(3):
            try:
                resp = haiku.messages.create(
                    model=HAIKU_MODEL, max_tokens=1024,
                    system=KEYWORDS_SYSTEM,
                    messages=[{"role": "user", "content":
                        f"Topic: {topic}\n\nAbstract:\n{abstract}\n\nExtract keywords."}]
                )
                text = resp.content[0].text.strip()
                if "```json" in text:
                    text = text.split("```json")[1].split("```")[0].strip()
                elif "```" in text:
                    text = text.split("```")[1].split("```")[0].strip()
                keywords = json.loads(text).get("keywords", [])
                break
            except Exception as e:
                msg = str(e)
                if ("rate_limit" in msg or "529" in msg or "overloaded" in msg) and attempt < 2:
                    wait = 30 * (attempt + 1)
                    print(f"    Rate limited, waiting {wait}s...")
                    time.sleep(wait)
                else:
                    print(f"    ERROR: {e}")
                    errors += 1
                    break
        if keywords:
            if not dry_run:
                for kw in keywords:
                    word = (kw.get("keyword") or "").lower().strip()
                    if word:
                        cur.execute("""
                            INSERT INTO memory.keywords (segment_id, keyword, relevance)
                            VALUES (%s, %s, %s)
                        """, (seg_id, word, kw.get("relevance", 0.5)))
                conn.commit()
            print(f"    → {len(keywords)} keywords")
            count += 1
        time.sleep(0.5)

    print(f"\n  Done: {count} segments, {errors} errors")


# =============================================================================
# Summary
# =============================================================================

def print_summary(cur):
    print(f"\n{'='*60}\nGEMINI CHRONICLE PIPELINE — SUMMARY\n{'='*60}")
    for table, label in [
        ("archive.conversations", "Conversations"),
        ("archive.messages",     "Messages     "),
        ("memory.segments",      "Segments     "),
        ("memory.abstracts",     "Abstracts    "),
        ("memory.embeddings",    "Embeddings   "),
        ("memory.keywords",      "Keywords     "),
    ]:
        cur.execute(f"SELECT COUNT(*) FROM {table}")
        print(f"  {label}: {cur.fetchone()[0]}")
    print(f"{'='*60}")


# =============================================================================
# Main
# =============================================================================

def main():
    parser = argparse.ArgumentParser(description="Gemini Chronicle Pipeline")
    parser.add_argument("--step",
                        choices=["segment", "abstract", "embed", "keywords", "all"],
                        default="all")
    parser.add_argument("--limit", type=int, default=0,
                        help="Max records per step (0=all)")
    parser.add_argument("--dry-run", action="store_true",
                        help="Parse/call APIs but don't write to DB")
    args = parser.parse_args()

    conn = get_db()
    cur  = conn.cursor()

    steps = (["segment", "abstract", "embed", "keywords"]
             if args.step == "all" else [args.step])

    haiku        = get_haiku()        if any(s in steps for s in ["segment","abstract","keywords"]) else None
    gemini_client = get_gemini()      if "embed" in steps else None

    try:
        if "segment"  in steps: run_segmentation(conn, cur, haiku,         args.limit, args.dry_run)
        if "abstract" in steps: run_abstraction(conn, cur, haiku,          args.limit, args.dry_run)
        if "embed"    in steps: run_embeddings(conn, cur, gemini_client,   args.limit, args.dry_run)
        if "keywords" in steps: run_keywords(conn, cur, haiku,             args.limit, args.dry_run)
    except KeyboardInterrupt:
        print("\nInterrupted — progress saved up to last commit.")
    finally:
        print_summary(cur)
        cur.close()
        conn.close()


if __name__ == "__main__":
    main()
