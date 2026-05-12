#!/usr/bin/env python3
"""
Zadarma Chronicle Pipeline
===========================
Fetches recorded calls from the Zadarma API, transcribes them (with speaker
diarization if HF_TOKEN is available), and ingests them into the claude DB
archive schema for downstream segmentation/embedding.

Tags each call as john, helen, or bawtl based on the caller ID.

Pipeline stages:
  1. Fetch recorded calls from Zadarma API (paginated 30-day chunks)
  2. Download MP3 to temp dir
  3. Transcribe with faster-whisper
  4. Diarize with pyannote (if HF_TOKEN set), else plain transcript
  5. Insert into archive schema (exports, conversations, messages)

Resumable: skips calls already present in archive by zadarma call_id.
Schema migration: adds metadata JSONB column to archive.conversations if absent.

Usage:
    python3 zadarma_pipeline.py [--since YYYY-MM-DD] [--limit N] [--dry-run]

Environment:
    ZADARMA_API_KEY, ZADARMA_SECRET  — Zadarma credentials
    HF_TOKEN                         — HuggingFace token (optional, for diarization)
    ANTHROPIC_API_KEY, POSTGRES_PASSWORD, DB_HOST, DB_PORT, DB_NAME, DB_USER
    ENV_PATH                         — path to .env file
"""

import argparse
import hashlib
import hmac
import base64
import json
import os
import re
import sys
import tempfile
import time
import uuid
from collections import OrderedDict
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

import psycopg2
import requests

# =============================================================================
# Config
# =============================================================================

DB_CONFIG = {
    "host": os.environ.get("DB_HOST", "127.0.0.1"),
    "port": int(os.environ.get("DB_PORT", 5432)),
    "dbname": os.environ.get("DB_NAME", "claude"),
    "user": os.environ.get("DB_USER", "postgres"),
}

WHISPER_MODEL = "base"          # tiny/base/small/medium — base is good for 8kHz telephony
EMBED_BATCH   = 5
ZADARMA_BASE  = "https://api.zadarma.com"
RECORDING_DIR = "/tmp/zadarma_recordings"

# CLID → account tag mapping
CLID_TAGS = {
    "DE SLEGTE": "john",
    "BAWTL":     "bawtl",
    "KARAMPELA": "helen",
}

# Known contacts: phone number → display name
# Add entries here as you identify recurring callers
CONTACTS = {}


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
    for key in ("POSTGRES_PASSWORD", "ZADARMA_API_KEY", "ZADARMA_SECRET",
                "HF_TOKEN", "ANTHROPIC_API_KEY"):
        if key in os.environ:
            env[key] = os.environ[key]
    return env


ENV = load_env()
ZADARMA_API_KEY = ENV.get("ZADARMA_API_KEY", "")
ZADARMA_SECRET  = ENV.get("ZADARMA_SECRET", "")
HF_TOKEN        = ENV.get("HF_TOKEN", "")


# =============================================================================
# Zadarma API
# =============================================================================

def zadarma_call(method, params=None):
    if params is None:
        params = {}
    params["format"] = "json"
    params_string = urlencode(OrderedDict(sorted(params.items())))
    data = method + params_string + hashlib.md5(params_string.encode("utf8")).hexdigest()
    h = hmac.new(ZADARMA_SECRET.encode("utf8"), data.encode("utf8"), hashlib.sha1)
    auth = ZADARMA_API_KEY + ":" + base64.b64encode(bytes(h.hexdigest(), "utf8")).decode()
    r = requests.get(f"{ZADARMA_BASE}{method}?{params_string}",
                     headers={"Authorization": auth}, timeout=30)
    r.raise_for_status()
    return r.json()


def fetch_recorded_calls(since: datetime, until: datetime):
    """Yield all recorded calls in [since, until], fetched in 30-day chunks."""
    chunk_start = since
    while chunk_start < until:
        chunk_end = min(chunk_start + timedelta(days=30), until)
        skip = 0
        while True:
            result = zadarma_call("/v1/statistics/pbx/", {
                "start": chunk_start.strftime("%Y-%m-%d %H:%M:%S"),
                "end":   chunk_end.strftime("%Y-%m-%d %H:%M:%S"),
                "skip":  skip,
                "limit": 1000,
            })
            stats = result.get("stats", [])
            if not stats:
                break
            for call in stats:
                if call.get("is_recorded") == "true" and call.get("seconds", 0) >= 5:
                    yield call
            if len(stats) < 1000:
                break
            skip += 1000
        chunk_start = chunk_end


def get_recording_link(call_id: str) -> str:
    result = zadarma_call("/v1/pbx/record/request/",
                          {"call_id": call_id, "lifetime": 3600})
    if result.get("status") != "success":
        raise RuntimeError(f"Failed to get recording link: {result}")
    return result["link"]


def download_mp3(link: str, dest_path: str):
    r = requests.get(link, timeout=60, stream=True)
    r.raise_for_status()
    with open(dest_path, "wb") as f:
        for chunk in r.iter_content(chunk_size=8192):
            f.write(chunk)


# =============================================================================
# Call metadata helpers
# =============================================================================

def extract_account_tag(clid: str) -> str:
    clid_upper = clid.upper()
    for pattern, tag in CLID_TAGS.items():
        if pattern in clid_upper:
            return tag
    # Internal PBX extension calls (e.g. "Extension 101")
    if "EXTENSION" in clid_upper:
        return "internal"
    return "unknown"


def extract_other_party(call: dict, account_tag: str) -> str:
    """Return a display name or number for the non-Zadarma party."""
    # The `sip` field holds the DID number used
    # `clid` holds our caller ID. The other party's number isn't directly in
    # the PBX stats — use the filename or sip as a proxy for now.
    number = call.get("sip", "unknown")
    return CONTACTS.get(number, number)


def call_to_name(call: dict, account_tag: str) -> str:
    ts = call.get("callstart", "")[:10]
    sip = call.get("sip", "")
    duration = call.get("seconds", 0)
    mins, secs = divmod(duration, 60)
    return f"Call [{account_tag}] {ts} ({mins}m{secs:02d}s) {sip}"


# =============================================================================
# Transcription & diarization
# =============================================================================

def load_whisper():
    from faster_whisper import WhisperModel
    print(f"  Loading Whisper {WHISPER_MODEL}...")
    # cpu int8 is fast enough for 8kHz telephony
    return WhisperModel(WHISPER_MODEL, device="cpu", compute_type="int8")


def load_diarizer():
    if not HF_TOKEN:
        print("  HF_TOKEN not set — skipping diarization (set HF_TOKEN to enable)")
        return None
    try:
        from pyannote.audio import Pipeline as PyAnnotePipeline
        print("  Loading pyannote speaker diarization pipeline...")
        pipeline = PyAnnotePipeline.from_pretrained(
            "pyannote/speaker-diarization-3.1",
            use_auth_token=HF_TOKEN,
        )
        return pipeline
    except Exception as e:
        print(f"  pyannote load failed ({e}) — falling back to no diarization")
        return None


def transcribe(whisper_model, mp3_path: str, diarizer=None):
    """
    Returns list of dicts: {speaker, start, end, text}

    If diarizer is available: aligns whisper segments to pyannote speaker turns.
    If not: returns segments with speaker='speaker_0' throughout.
    """
    # Transcribe
    segments, info = whisper_model.transcribe(
        mp3_path,
        beam_size=5,
        language="en",
        vad_filter=True,
    )
    whisper_segs = [
        {"start": s.start, "end": s.end, "text": s.text.strip()}
        for s in segments
        if s.text.strip()
    ]

    if not whisper_segs:
        return []

    if diarizer is None:
        for seg in whisper_segs:
            seg["speaker"] = "speaker_0"
        return whisper_segs

    # Diarize
    diarization = diarizer(mp3_path)
    # Build speaker timeline: list of (start, end, speaker_label)
    turns = [(turn.start, turn.end, label)
             for turn, _, label in diarization.itertracks(yield_label=True)]

    # Assign each whisper segment to the speaker with most overlap
    def dominant_speaker(seg_start, seg_end):
        best, best_overlap = "speaker_0", 0.0
        for t_start, t_end, label in turns:
            overlap = max(0.0, min(seg_end, t_end) - max(seg_start, t_start))
            if overlap > best_overlap:
                best, best_overlap = label, overlap
        return best

    for seg in whisper_segs:
        seg["speaker"] = dominant_speaker(seg["start"], seg["end"])

    return whisper_segs


# =============================================================================
# Database
# =============================================================================

def get_connection():
    config = dict(DB_CONFIG)
    if ENV.get("POSTGRES_PASSWORD"):
        config["password"] = ENV["POSTGRES_PASSWORD"]
    return psycopg2.connect(**config)


def ensure_metadata_column(conn):
    """Add metadata JSONB column to archive.conversations if not present."""
    with conn.cursor() as cur:
        cur.execute("""
            SELECT column_name FROM information_schema.columns
            WHERE table_schema = 'archive'
              AND table_name   = 'conversations'
              AND column_name  = 'metadata'
        """)
        if not cur.fetchone():
            print("Adding metadata column to archive.conversations...")
            cur.execute("""
                ALTER TABLE archive.conversations
                ADD COLUMN metadata JSONB
            """)
            conn.commit()


def is_already_ingested(conn, call_id: str) -> bool:
    with conn.cursor() as cur:
        cur.execute("""
            SELECT 1 FROM archive.conversations
            WHERE source = 'zadarma'
              AND metadata->>'call_id' = %s
            LIMIT 1
        """, (call_id,))
        return bool(cur.fetchone())


def get_or_create_export(conn, run_date: datetime) -> int:
    with conn.cursor() as cur:
        cur.execute("""
            SELECT id FROM archive.exports
            WHERE file_path = 'zadarma-api'
              AND export_date::date = %s
        """, (run_date.date(),))
        row = cur.fetchone()
        if row:
            return row[0]
        cur.execute("""
            INSERT INTO archive.exports (export_date, file_path, conversation_count)
            VALUES (%s, 'zadarma-api', 0)
            RETURNING id
        """, (run_date,))
        conn.commit()
        return cur.fetchone()[0]


def increment_export_count(conn, export_id: int):
    with conn.cursor() as cur:
        cur.execute("""
            UPDATE archive.exports
            SET conversation_count = COALESCE(conversation_count, 0) + 1
            WHERE id = %s
        """, (export_id,))
        conn.commit()


def ingest_call(conn, export_id: int, call: dict, segments: list, account_tag: str):
    call_id   = call["call_id"]
    callstart = datetime.strptime(call["callstart"], "%Y-%m-%d %H:%M:%S").replace(
        tzinfo=timezone.utc
    )
    other_party = extract_other_party(call, account_tag)
    name = call_to_name(call, account_tag)

    metadata = {
        "call_id":     call_id,
        "account_tag": account_tag,
        "sip":         call.get("sip", ""),
        "clid":        call.get("clid", ""),
        "duration":    call.get("seconds", 0),
        "disposition": call.get("disposition", ""),
        "destination": call.get("destination", 0),
        "other_party": other_party,
        "diarized":    any(s["speaker"] != "speaker_0" or
                           len(set(s["speaker"] for s in segments)) > 1
                           for s in segments),
    }

    conv_uuid = str(uuid.uuid4())

    with conn.cursor() as cur:
        cur.execute("""
            INSERT INTO archive.conversations
                (export_id, uuid, name, source, account_uuid, created_at, updated_at,
                 message_count, metadata)
            VALUES (%s, %s, %s, 'zadarma', %s, %s, %s, %s, %s)
            RETURNING id
        """, (
            export_id, conv_uuid, name,
            account_tag,
            callstart, callstart,
            len(segments),
            json.dumps(metadata),
        ))
        conv_id = cur.fetchone()[0]

        for idx, seg in enumerate(segments):
            msg_uuid = str(uuid.uuid4())
            ts = callstart + timedelta(seconds=seg["start"])
            cur.execute("""
                INSERT INTO archive.messages
                    (conversation_id, uuid, sender, text, message_index,
                     created_at, updated_at, content)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            """, (
                conv_id, msg_uuid,
                seg["speaker"],
                seg["text"],
                idx,
                ts, ts,
                json.dumps({"start": seg["start"], "end": seg["end"]}),
            ))

        conn.commit()

    increment_export_count(conn, export_id)
    return conv_id


# =============================================================================
# Main
# =============================================================================

def main():
    parser = argparse.ArgumentParser(description="Zadarma chronicle pipeline")
    parser.add_argument("--since", default="2024-01-01",
                        help="Start date for historical backfill (YYYY-MM-DD)")
    parser.add_argument("--limit", type=int, default=0,
                        help="Max calls to process (0 = unlimited)")
    parser.add_argument("--dry-run", action="store_true",
                        help="Fetch and print calls without ingesting")
    args = parser.parse_args()

    since = datetime.strptime(args.since, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    until = datetime.now(timezone.utc)

    if not ZADARMA_API_KEY or not ZADARMA_SECRET:
        sys.exit("ZADARMA_API_KEY and ZADARMA_SECRET must be set in env or .env file")

    os.makedirs(RECORDING_DIR, exist_ok=True)
    conn = get_connection()
    ensure_metadata_column(conn)

    # Load models once
    whisper_model = load_whisper()
    diarizer      = load_diarizer()

    export_id = get_or_create_export(conn, until)
    processed = 0

    print(f"\nFetching recorded calls from {args.since} to {until.date()}...")

    for call in fetch_recorded_calls(since, until):
        call_id = call["call_id"]

        if args.dry_run:
            print(f"  [dry-run] {call['callstart']} | {call.get('clid','?')} | "
                  f"{call.get('seconds',0)}s | {call_id}")
            continue

        if is_already_ingested(conn, call_id):
            print(f"  skip (already ingested): {call_id}")
            continue

        account_tag = extract_account_tag(call.get("clid", ""))
        print(f"  {call['callstart']} [{account_tag}] {call.get('seconds',0)}s — {call_id}")

        mp3_path = os.path.join(RECORDING_DIR, f"{call_id}.mp3")
        try:
            link = get_recording_link(call_id)
            download_mp3(link, mp3_path)
            segments = transcribe(whisper_model, mp3_path, diarizer)

            if not segments:
                print(f"    no speech detected — skipping")
                continue

            conv_id = ingest_call(conn, export_id, call, segments, account_tag)
            speakers = set(s["speaker"] for s in segments)
            print(f"    ingested conv {conv_id}: {len(segments)} segments, "
                  f"speakers: {', '.join(sorted(speakers))}")
            processed += 1

        except Exception as e:
            print(f"    ERROR: {e}")
        finally:
            if os.path.exists(mp3_path):
                os.unlink(mp3_path)

        if args.limit and processed >= args.limit:
            print(f"\nReached --limit {args.limit}, stopping.")
            break

    conn.close()
    print(f"\nDone. {processed} calls ingested.")
    if processed > 0:
        print("Run the standard segment/abstract/embed pipeline to process these conversations.")


if __name__ == "__main__":
    main()
