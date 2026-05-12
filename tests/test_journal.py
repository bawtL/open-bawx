"""Tests for write-back / journaling."""
import sys
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.journal import session_journal
from core.context import session_start
from core.db import get_connection
from core.config import load_config

CONFIG = load_config()


def _cleanup_test_entries(ids):
    """Remove test entries after verification."""
    if not ids:
        return
    conn = get_connection(CONFIG)
    cur = conn.cursor()
    try:
        placeholders = ",".join(["%s"] * len(ids))
        cur.execute(f"DELETE FROM memory.journal WHERE id IN ({placeholders})", ids)
        conn.commit()
    finally:
        cur.close()
        conn.close()


def test_journal_writes_entries():
    result = session_journal(CONFIG, entries=[
        {"entry_type": "idea", "title": "Test idea", "body": "This is a test journal entry."},
    ], person_id=1)

    assert result["written"] == 1
    assert len(result["ids"]) == 1
    assert result["session_date"] is not None

    _cleanup_test_entries(result["ids"])


def test_journal_writes_multiple_entries():
    result = session_journal(CONFIG, entries=[
        {"entry_type": "idea", "title": "First thought", "body": "An idea about concept linking."},
        {"entry_type": "question", "title": "Open question", "body": "How should TinyBERTs prioritize?"},
        {"entry_type": "reflection", "body": "The session_start briefing feels right."},
    ], person_id=1)

    assert result["written"] == 3
    assert len(result["ids"]) == 3

    _cleanup_test_entries(result["ids"])


def test_journal_skips_invalid_entries():
    result = session_journal(CONFIG, entries=[
        {"entry_type": "idea", "body": "Valid entry."},
        {"title": "Missing type"},  # no entry_type
        {"entry_type": "idea"},     # no body
    ], person_id=1)

    assert result["written"] == 1

    _cleanup_test_entries(result["ids"])


def test_journal_empty_list():
    result = session_journal(CONFIG, entries=[], person_id=1)
    assert result["written"] == 0
    assert result["ids"] == []


def test_journal_entries_appear_in_session_start():
    """The full loop: journal writes, session_start reads them back."""
    result = session_journal(CONFIG, entries=[
        {"entry_type": "idea", "title": "Loop test", "body": "Testing the full write-read loop."},
    ], person_id=1)

    assert result["written"] == 1

    # Now session_start should pick up the entry
    briefing = session_start(CONFIG, person_id=1)
    thoughts = briefing["own_recent_thoughts"]

    found = any(t["title"] == "Loop test" for t in thoughts)
    assert found, f"Journal entry not found in session_start. Got: {thoughts}"

    _cleanup_test_entries(result["ids"])
