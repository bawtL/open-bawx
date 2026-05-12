#!/bin/bash
# Chronicle auto-ingest hook — fires on Claude Code session end (Stop event)
# Reads session context from stdin, uploads JSONL to VPS chronicle inbox.

PAYLOAD=$(cat)
SESSION_ID=$(echo "$PAYLOAD" | python3 -c "
import json, sys
try:
    d = json.load(sys.stdin)
    print(d.get('session_id', ''))
except:
    print('')
" 2>/dev/null)

if [ -z "$SESSION_ID" ]; then
    exit 0
fi

# Find the JSONL file — search all project dirs
JSONL=$(find "$HOME/.claude/projects" -name "${SESSION_ID}.jsonl" 2>/dev/null | head -1)

if [ ! -f "$JSONL" ]; then
    exit 0
fi

# Upload to VPS inbox (silent, non-blocking failure)
scp -q -o ConnectTimeout=10 "$JSONL" aegis:~/chronicle-inbox/ 2>/dev/null || true

# Regenerate STATUS.md from aegis DB
# (project-specific hook) > /dev/null 2>&1 || true

# Finalise systems.session — update body with complete daily activity or create if missing
python3 - <<'PYEOF'
import subprocess, datetime, sys

def ssh_psql(sql):
    try:
        r = subprocess.run(
            ['ssh', '-o', 'ConnectTimeout=8', '-o', 'BatchMode=yes',
             '-o', 'StrictHostKeyChecking=no', 'aegis',
             'sudo -u postgres psql -d aegis -t -A'],
            input=sql, capture_output=True, text=True, timeout=15
        )
        return r.stdout.strip() if r.returncode == 0 else ''
    except Exception:
        return ''

today = datetime.date.today().isoformat()

ACTIVITY_SQL = """
SELECT line FROM (
  SELECT '  [decision] ' || title AS line, created_at AS ts
    FROM projects.decisions WHERE created_at::date = CURRENT_DATE
  UNION ALL
  SELECT '  [' || entry_type || '] ' || title, created_at
    FROM research.entries WHERE created_at::date = CURRENT_DATE
  UNION ALL
  SELECT '  [changelog] ' || title, ts
    FROM systems.changelog WHERE ts::date = CURRENT_DATE AND actor = 'claude'
) a ORDER BY ts;
"""

TASKS_SQL = """
SELECT '  [' || status || '] ' || title
FROM projects.tasks
WHERE assignee = 'claude' AND status NOT IN ('complete', 'done')
ORDER BY CASE priority WHEN 'high' THEN 1 WHEN 'normal' THEN 2 ELSE 3 END, id;
"""

activity = ssh_psql(ACTIVITY_SQL)
tasks = ssh_psql(TASKS_SQL)

parts = [f"Auto-generated at session end — {today}"]
if activity:
    parts.append(f"\nLogged today:\n{activity}")
else:
    parts.append("\nNo DB activity logged this session.")
if tasks:
    parts.append(f"\nOpen tasks (claude):\n{tasks}")

body = '\n'.join(parts)
title = f"Session end — {today}"

existing_id = ssh_psql(
    "SELECT id FROM systems.session WHERE ei='claude' AND status='active' "
    "ORDER BY created_at DESC LIMIT 1;"
)

body_esc = body.replace("'", "''")
title_esc = title.replace("'", "''")

if existing_id.strip():
    try:
        existing_id_int = int(existing_id.strip())
    except ValueError:
        existing_id_int = None
    if existing_id_int is not None:
        ssh_psql(
            f"UPDATE systems.session SET body='{body_esc}', title='{title_esc}' "
            f"WHERE id={existing_id_int};"
        )
else:
    ssh_psql(
        f"INSERT INTO systems.session (ei, title, body, status) "
        f"VALUES ('claude', '{title_esc}', '{body_esc}', 'active');"
    )
PYEOF
