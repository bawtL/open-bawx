"""Write-back / journaling — the EI remembering."""
from datetime import date

from core.db import get_connection


def session_journal(
    config: dict,
    entries: list[dict],
    person_id: int = 0,
) -> dict:
    """Write journal entries — the EI's own thoughts, observations, ideas.

    Each entry is a distilled thought, not raw transcript. The EI decides
    what matters enough to remember.

    Args:
        config: Application config dict
        entries: List of dicts, each with:
            - entry_type: 'summary' | 'observation' | 'idea' | 'reflection' | 'question'
            - title: Short label (optional)
            - body: The thought, stated clearly and self-contained
        person_id: Who this session was with (0 = default, None = no person)
    """
    if person_id == 0:
        person_id = config["defaults"]["person_id"]

    if not entries:
        return {"written": 0, "ids": []}

    conn = get_connection(config)
    cur = conn.cursor()

    try:
        ids = []
        for entry in entries:
            entry_type = entry.get("entry_type")
            title = entry.get("title")
            body = entry.get("body")

            if not entry_type or not body:
                continue

            cur.execute("""
                INSERT INTO memory.journal (person_id, session_date, entry_type, title, body)
                VALUES (%s, CURRENT_DATE, %s, %s, %s)
                RETURNING id
            """, (person_id, entry_type, title, body))

            row = cur.fetchone()
            if row:
                ids.append(row[0])

        conn.commit()

        return {
            "written": len(ids),
            "ids": ids,
            "session_date": str(date.today()),
        }

    except Exception:
        conn.rollback()
        raise

    finally:
        cur.close()
        conn.close()
