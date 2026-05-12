# Phase 1.2: Session Context Assembly — Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task.

**Goal:** Build the cognitive-core service that absorbs the memory-server and adds session context assembly — the EI waking up with presence.

**Architecture:** New Python service at `/home/claude/projects/cognitive-core/` on VPS. Core logic in `core/` modules, FastMCP wraps them as tools. Replaces the memory-server process. Claude Code MCP config updated to point to cognitive-core.

**Tech Stack:** Python 3.12, FastMCP (mcp package), psycopg2-binary, voyageai, pyyaml

---

### Task 1: Scaffold the project structure

**Files:**
- Create: `cognitive-core/core/__init__.py`
- Create: `cognitive-core/core/db.py`
- Create: `cognitive-core/core/embeddings.py`
- Create: `cognitive-core/requirements.txt`
- Create: `cognitive-core/config.yaml`
- Create: `cognitive-core/tests/__init__.py`

**Step 1: Create directory structure**

Run on VPS:
```bash
cd /home/claude/projects/cognitive-core
mkdir -p core tests
touch core/__init__.py tests/__init__.py
```

**Step 2: Create requirements.txt**

```
mcp
psycopg2-binary
voyageai
pyyaml
pytest
```

**Step 3: Migrate db.py from memory-server**

Copy `/home/claude/projects/chronicle/memory-server/db.py` to `core/db.py`.
No changes needed — the module is already config-driven and clean.

```python
"""Database connection layer. Config-driven, reads password from env or .env file."""

import os
import psycopg2


def load_env(env_path):
    """Load key=value pairs from a .env file."""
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
    return env


def get_connection(config):
    """Create a psycopg2 connection from config dict."""
    env_path = config.get("env_path", "")
    file_env = load_env(env_path) if env_path else {}

    db = config["database"]
    password_key = db.get("password_env", "POSTGRES_PASSWORD")
    password = os.environ.get(password_key) or file_env.get(password_key)

    return psycopg2.connect(
        host=db["host"],
        port=db["port"],
        dbname=db["dbname"],
        user=db["user"],
        password=password,
    )
```

**Step 4: Migrate embeddings.py from memory-server**

Copy `/home/claude/projects/chronicle/memory-server/embeddings.py` to `core/embeddings.py`.
No changes needed.

```python
"""Query-time embedding via Voyage API. Config-driven."""

import os
import voyageai

from core.db import load_env

_client = None


def get_client(config):
    global _client
    if _client is None:
        env_path = config.get("env_path", "")
        file_env = load_env(env_path) if env_path else {}

        voyage_cfg = config["voyage"]
        api_key_env = voyage_cfg.get("api_key_env", "VOYAGE_API_KEY")
        api_key = os.environ.get(api_key_env) or file_env.get(api_key_env)
        _client = voyageai.Client(api_key=api_key)
    return _client


def embed_query(query, config):
    """Embed a search query string. Returns a list of floats."""
    client = get_client(config)
    model = config["voyage"]["model"]
    result = client.embed([query], model=model, input_type="query")
    return result.embeddings[0]
```

Note: The only change from the original is the import path: `from db import load_env`
becomes `from core.db import load_env`.

**Step 5: Create config.yaml**

```yaml
server:
  name: "cognitive-core"
  version: "0.1.0"

database:
  host: "127.0.0.1"
  port: 5432
  dbname: "claude"
  user: "postgres"
  password_env: "POSTGRES_PASSWORD"

voyage:
  api_key_env: "VOYAGE_API_KEY"
  model: "voyage-3"
  dimensions: 1024

defaults:
  person_id: 1
  search_limit: 5
  similarity_threshold: 0.3
  context_days: 7
  context_recent_limit: 5
  context_observations_limit: 10
  context_relationships_limit: 5

env_path: ".env"
```

**Step 6: Install dependencies**

Run on VPS:
```bash
cd /home/claude/projects/cognitive-core
pip3 install -r requirements.txt
```

**Step 7: Commit**

```bash
git add -A
git commit -m "scaffold: project structure with migrated db and embeddings modules"
```

---

### Task 2: Migrate search tools to core/search.py

**Files:**
- Create: `cognitive-core/core/search.py`

**Step 1: Write the test**

Create `tests/test_search.py`:

```python
"""Smoke tests for migrated search tools."""
import sys
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.search import memory_search, identity_recall, memory_context
from core.config import load_config

CONFIG = load_config()


def test_memory_search_returns_results():
    results = memory_search(CONFIG, query="knowledge pipeline architecture")
    assert isinstance(results, list)
    assert len(results) > 0
    assert "segment_id" in results[0]
    assert "similarity" in results[0]


def test_identity_recall_returns_person():
    result = identity_recall(CONFIG, person_id=1, observation_type="preference")
    assert result["person"] == "John"
    assert result["observation_count"] > 0


def test_memory_context_returns_briefing():
    ctx = memory_context(CONFIG, topic="Aegis architecture")
    assert ctx["topic"] == "Aegis architecture"
    assert ctx["stats"]["total_matching_segments"] > 0
```

**Step 2: Create core/config.py**

```python
"""Configuration loader."""
import os
import yaml


def load_config():
    config_path = os.environ.get(
        "COGNITIVE_CORE_CONFIG",
        os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "config.yaml")
    )
    with open(config_path) as f:
        return yaml.safe_load(f)
```

**Step 3: Run test to verify it fails**

Run on VPS:
```bash
cd /home/claude/projects/cognitive-core
python3 -m pytest tests/test_search.py -v
```
Expected: FAIL — `core.search` does not exist yet.

**Step 4: Extract search logic from memory-server server.py into core/search.py**

The three functions (`memory_search`, `identity_recall`, `memory_context`) move from
`server.py` to `core/search.py`. Key change: each function takes `config` as its
first argument instead of reading the global `CONFIG`. No other logic changes.

```python
"""Search and identity tools — migrated from memory-server."""
from core.db import get_connection
from core.embeddings import embed_query


def memory_search(
    config: dict,
    query: str,
    limit: int = 0,
    keywords: list[str] | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
) -> list[dict]:
    """Search memory by semantic similarity."""
    if limit <= 0:
        limit = config["defaults"]["search_limit"]
    threshold = config["defaults"]["similarity_threshold"]

    query_vec = embed_query(query, config)
    vec_literal = "[" + ",".join(str(v) for v in query_vec) + "]"

    conn = get_connection(config)
    cur = conn.cursor()

    try:
        where_clauses = []
        params = []

        if keywords:
            where_clauses.append("""
                s.id IN (
                    SELECT segment_id FROM memory.keywords
                    WHERE keyword ILIKE ANY(%s)
                )
            """)
            params.append([f"%{k}%" for k in keywords])

        if date_from:
            where_clauses.append("c.created_at >= %s")
            params.append(date_from)

        if date_to:
            where_clauses.append("c.created_at <= %s")
            params.append(date_to)

        where_sql = ""
        if where_clauses:
            where_sql = "AND " + " AND ".join(where_clauses)

        sql = f"""
            SELECT
                s.id AS segment_id,
                s.topic,
                a.abstract,
                c.name AS conversation_name,
                c.created_at::date AS conversation_date,
                COALESCE(c.source, 'claude-ai') AS source,
                1 - (e.embedding <=> %s::vector) AS similarity
            FROM memory.embeddings e
            JOIN memory.abstracts a ON a.id = e.abstract_id
            JOIN memory.segments s ON s.id = e.segment_id
            JOIN archive.conversations c ON c.id = s.conversation_id
            WHERE 1=1 {where_sql}
            ORDER BY e.embedding <=> %s::vector
            LIMIT %s
        """
        cur.execute(sql, [vec_literal] + params + [vec_literal, limit])

        results = []
        for row in cur.fetchall():
            sim = float(row[6])
            if sim < threshold:
                continue
            results.append({
                "segment_id": row[0],
                "topic": row[1],
                "abstract": row[2],
                "conversation_name": row[3],
                "conversation_date": str(row[4]),
                "source": row[5],
                "similarity": round(sim, 4),
            })

        return results

    finally:
        cur.close()
        conn.close()


def identity_recall(
    config: dict,
    person_id: int = 0,
    observation_type: str | None = None,
    domain: str | None = None,
    tag: str | None = None,
    dimension: str | None = None,
    include_evidence: bool = False,
) -> dict:
    """Query identity observations and relationships for a person."""
    if person_id <= 0:
        person_id = config["defaults"]["person_id"]

    conn = get_connection(config)
    cur = conn.cursor()

    try:
        cur.execute("SELECT name FROM identity.people WHERE id = %s", (person_id,))
        row = cur.fetchone()
        person_name = row[0] if row else "Unknown"

        # --- Observations ---
        obs_where = ["o.person_id = %s", "o.status = 'active'"]
        obs_params = [person_id]

        if observation_type:
            obs_where.append("o.observation_type = %s")
            obs_params.append(observation_type)
        if domain:
            obs_where.append("o.domain = %s")
            obs_params.append(domain)
        if tag:
            obs_where.append("""
                o.id IN (SELECT observation_id FROM identity.observation_tags WHERE tag ILIKE %s)
            """)
            obs_params.append(f"%{tag}%")

        obs_where_sql = " AND ".join(obs_where)
        obs_sql = f"""
            SELECT o.id, o.observation_type, o.domain, o.title, o.body,
                   o.confidence,
                   (SELECT COUNT(*) FROM identity.observation_evidence oe WHERE oe.observation_id = o.id) AS evidence_count
            FROM identity.observations o
            WHERE {obs_where_sql}
            ORDER BY o.confidence DESC, o.last_reinforced DESC NULLS LAST
        """
        cur.execute(obs_sql, obs_params)
        observations = []
        for row in cur.fetchall():
            obs = {
                "id": row[0],
                "type": row[1],
                "domain": row[2],
                "title": row[3],
                "body": row[4],
                "confidence": float(row[5]) if row[5] else 0.5,
                "evidence_count": row[6],
            }
            if include_evidence:
                cur.execute("""
                    SELECT s.id, s.topic, oe.relevance
                    FROM identity.observation_evidence oe
                    JOIN memory.segments s ON s.id = oe.segment_id
                    WHERE oe.observation_id = %s
                    ORDER BY oe.relevance DESC NULLS LAST
                    LIMIT 3
                """, (row[0],))
                obs["evidence"] = [
                    {"segment_id": e[0], "topic": e[1], "relevance": float(e[2]) if e[2] else None}
                    for e in cur.fetchall()
                ]
            observations.append(obs)

        # --- Relationships ---
        rel_where = ["r.person_id = %s", "r.status = 'active'"]
        rel_params = [person_id]

        if dimension:
            rel_where.append("r.dimension = %s")
            rel_params.append(dimension)

        rel_where_sql = " AND ".join(rel_where)
        rel_sql = f"""
            SELECT r.id, r.dimension, r.title, r.body, r.confidence
            FROM identity.relationships r
            WHERE {rel_where_sql}
            ORDER BY r.confidence DESC, r.last_reinforced DESC NULLS LAST
        """
        cur.execute(rel_sql, rel_params)
        relationships = [
            {
                "id": row[0],
                "dimension": row[1],
                "title": row[2],
                "body": row[3],
                "confidence": float(row[4]) if row[4] else 0.5,
            }
            for row in cur.fetchall()
        ]

        return {
            "person": person_name,
            "person_id": person_id,
            "observations": observations,
            "observation_count": len(observations),
            "relationships": relationships,
            "relationship_count": len(relationships),
        }

    finally:
        cur.close()
        conn.close()


def memory_context(
    config: dict,
    topic: str,
    limit: int = 5,
) -> dict:
    """Structured context briefing combining memory search with identity."""
    memories = memory_search(config, query=topic, limit=limit)

    if not memories:
        return {
            "topic": topic,
            "memories": [],
            "related_observations": [],
            "stats": {"total_matching_segments": 0},
        }

    conn = get_connection(config)
    cur = conn.cursor()

    try:
        segment_ids = [m["segment_id"] for m in memories]
        placeholders = ",".join(["%s"] * len(segment_ids))

        cur.execute(f"""
            SELECT DISTINCT o.id, o.observation_type, o.domain, o.title, o.body, o.confidence
            FROM identity.observations o
            JOIN identity.observation_evidence oe ON oe.observation_id = o.id
            WHERE oe.segment_id IN ({placeholders})
              AND o.status = 'active'
            ORDER BY o.confidence DESC
        """, segment_ids)

        related_obs = [
            {
                "id": row[0],
                "type": row[1],
                "domain": row[2],
                "title": row[3],
                "body": row[4],
                "confidence": float(row[5]) if row[5] else 0.5,
            }
            for row in cur.fetchall()
        ]

        dates = [m["conversation_date"] for m in memories if m["conversation_date"]]

        return {
            "topic": topic,
            "memories": memories,
            "related_observations": related_obs,
            "stats": {
                "total_matching_segments": len(memories),
                "date_range": [min(dates), max(dates)] if dates else [],
                "related_observation_count": len(related_obs),
            },
        }

    finally:
        cur.close()
        conn.close()
```

**Step 5: Run tests to verify they pass**

Run on VPS:
```bash
cd /home/claude/projects/cognitive-core
python3 -m pytest tests/test_search.py -v
```
Expected: 3 PASS

**Step 6: Commit**

```bash
git add core/config.py core/search.py tests/test_search.py
git commit -m "feat: migrate search tools from memory-server to core/search"
```

---

### Task 3: Build the MCP server with existing tools

**Files:**
- Create: `cognitive-core/server.py`

**Step 1: Write the test**

Create `tests/test_server.py`:

```python
"""Verify MCP server registers all expected tools."""
import sys
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from server import mcp


def test_server_has_expected_tools():
    tools = mcp._tool_manager._tools
    tool_names = set(tools.keys())
    assert "memory_search" in tool_names
    assert "identity_recall" in tool_names
    assert "memory_context" in tool_names
```

Note: This test inspects FastMCP internals. If the internal attribute path differs,
adjust accordingly — check with `dir(mcp._tool_manager)` or `dir(mcp)`.

**Step 2: Run test to verify it fails**

Run on VPS:
```bash
cd /home/claude/projects/cognitive-core
python3 -m pytest tests/test_server.py -v
```
Expected: FAIL — `server.py` does not exist yet.

**Step 3: Create server.py**

```python
#!/usr/bin/env python3
"""
EI Cognitive Core — MCP Server
================================
Absorbs and extends the memory-server.
Tools: memory_search, identity_recall, memory_context, session_start.
"""

from mcp.server.fastmcp import FastMCP
from core.config import load_config
from core.search import (
    memory_search as _memory_search,
    identity_recall as _identity_recall,
    memory_context as _memory_context,
)

CONFIG = load_config()

mcp = FastMCP(CONFIG["server"]["name"])


# =============================================================================
# Migrated tools — identical signatures to memory-server
# =============================================================================

@mcp.tool()
def memory_search(
    query: str,
    limit: int = 0,
    keywords: list[str] | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
) -> list[dict]:
    """Search the EI's memory by meaning. Returns conversation segments
    ranked by semantic similarity to the query.

    Args:
        query: Natural language search query
        limit: Max results (0 = use default from config)
        keywords: Optional keyword filter — segments must match at least one
        date_from: Optional ISO date lower bound (e.g. '2025-08-01')
        date_to: Optional ISO date upper bound (e.g. '2026-03-01')
    """
    return _memory_search(CONFIG, query=query, limit=limit, keywords=keywords,
                          date_from=date_from, date_to=date_to)


@mcp.tool()
def identity_recall(
    person_id: int = 0,
    observation_type: str | None = None,
    domain: str | None = None,
    tag: str | None = None,
    dimension: str | None = None,
    include_evidence: bool = False,
) -> dict:
    """Query the EI's knowledge about a person — observations, traits,
    preferences, and relationship dynamics.

    Args:
        person_id: Person to query (0 = use default from config)
        observation_type: Filter observations by type (e.g. 'preference', 'trait')
        domain: Filter observations by domain (e.g. 'tools', 'communication')
        tag: Filter observations by tag
        dimension: Filter relationships by dimension (e.g. 'trust', 'intellectual_dynamic')
        include_evidence: If true, include source segment references
    """
    return _identity_recall(CONFIG, person_id=person_id, observation_type=observation_type,
                            domain=domain, tag=tag, dimension=dimension,
                            include_evidence=include_evidence)


@mcp.tool()
def memory_context(
    topic: str,
    limit: int = 5,
) -> dict:
    """Get a structured context briefing for a topic. Combines semantic memory
    search with related identity observations.

    Args:
        topic: Topic to gather context about
        limit: Number of memory segments to include
    """
    return _memory_context(CONFIG, topic=topic, limit=limit)


# =============================================================================
# Entry point
# =============================================================================

if __name__ == "__main__":
    mcp.run(transport="stdio")
```

**Step 4: Run tests to verify they pass**

Run on VPS:
```bash
cd /home/claude/projects/cognitive-core
python3 -m pytest tests/test_server.py -v
```
Expected: PASS

**Step 5: Run a live smoke test**

Run on VPS:
```bash
cd /home/claude/projects/cognitive-core
python3 -c "
from server import memory_search, identity_recall, memory_context
r = memory_search(query='knowledge pipeline')
print('Search:', len(r), 'results')
i = identity_recall(person_id=1)
print('Identity:', i['person'], '-', i['observation_count'], 'observations')
c = memory_context(topic='Aegis')
print('Context:', c['stats']['total_matching_segments'], 'segments')
print('ALL OK')
"
```
Expected: Results matching the old memory-server output.

**Step 6: Commit**

```bash
git add server.py tests/test_server.py
git commit -m "feat: MCP server with migrated search tools"
```

---

### Task 4: Build session context assembly (core/context.py)

**Files:**
- Create: `cognitive-core/core/context.py`
- Create: `cognitive-core/tests/test_context.py`

**Step 1: Write the test**

Create `tests/test_context.py`:

```python
"""Tests for session context assembly."""
import sys
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.context import session_start
from core.config import load_config

CONFIG = load_config()


def test_session_start_returns_structure():
    result = session_start(CONFIG, person_id=1)
    assert "person" in result
    assert "briefing_date" in result
    assert "recent_conversations" in result
    assert "identity" in result
    assert "key_observations" in result["identity"]
    assert "relationship" in result["identity"]
    assert "own_recent_thoughts" in result
    assert result["topic_context"] is None  # no hint given


def test_session_start_with_topic_hint():
    result = session_start(CONFIG, person_id=1, topic_hint="Aegis architecture")
    assert result["topic_context"] is not None
    assert len(result["topic_context"]) > 0
    assert "similarity" in result["topic_context"][0]


def test_session_start_recent_conversations_have_dates():
    result = session_start(CONFIG, person_id=1)
    if result["recent_conversations"]:
        conv = result["recent_conversations"][0]
        assert "date" in conv
        assert "topic" in conv
        assert "abstract" in conv


def test_session_start_identity_has_observations():
    result = session_start(CONFIG, person_id=1)
    assert len(result["identity"]["key_observations"]) > 0
    obs = result["identity"]["key_observations"][0]
    assert "title" in obs
    assert "body" in obs
    assert "confidence" in obs
```

**Step 2: Run test to verify it fails**

Run on VPS:
```bash
cd /home/claude/projects/cognitive-core
python3 -m pytest tests/test_context.py -v
```
Expected: FAIL — `core.context` does not exist.

**Step 3: Create core/context.py**

```python
"""Session context assembly — the EI waking up."""
from datetime import date, timedelta

from core.db import get_connection
from core.search import memory_search, identity_recall


def session_start(
    config: dict,
    person_id: int = 0,
    topic_hint: str | None = None,
    days: int = 0,
) -> dict:
    """Assemble context for session start.

    Args:
        config: Application config dict
        person_id: Who is this session with (0 = default from config)
        topic_hint: Optional topic to include targeted memory recall
        days: How many days of recent conversations to include (0 = config default)
    """
    if person_id <= 0:
        person_id = config["defaults"]["person_id"]
    if days <= 0:
        days = config["defaults"].get("context_days", 7)

    recent_limit = config["defaults"].get("context_recent_limit", 5)
    obs_limit = config["defaults"].get("context_observations_limit", 10)
    rel_limit = config["defaults"].get("context_relationships_limit", 5)

    # --- Recent conversations ---
    recent = _get_recent_conversations(config, days=days, limit=recent_limit)

    # --- Identity: observations and relationships ---
    identity_data = identity_recall(config, person_id=person_id)
    key_observations = identity_data["observations"][:obs_limit]
    relationships = identity_data["relationships"][:rel_limit]

    # --- EI's own recent thoughts (journal entries) ---
    own_thoughts = _get_own_recent_thoughts(config, person_id=person_id, days=days)

    # --- Topic-specific recall (only if hint provided) ---
    topic_context = None
    if topic_hint:
        topic_results = memory_search(config, query=topic_hint, limit=5)
        topic_context = topic_results if topic_results else []

    return {
        "person": identity_data["person"],
        "briefing_date": str(date.today()),
        "recent_conversations": recent,
        "identity": {
            "key_observations": [
                {
                    "title": o["title"],
                    "body": o["body"],
                    "type": o["type"],
                    "domain": o.get("domain"),
                    "confidence": o["confidence"],
                }
                for o in key_observations
            ],
            "relationship": [
                {
                    "dimension": r["dimension"],
                    "title": r["title"],
                    "body": r["body"],
                    "confidence": r["confidence"],
                }
                for r in relationships
            ],
        },
        "own_recent_thoughts": own_thoughts,
        "topic_context": topic_context,
    }


def _get_recent_conversations(config: dict, days: int, limit: int) -> list[dict]:
    """Fetch recent conversations with their top segment abstracts."""
    cutoff = date.today() - timedelta(days=days)

    conn = get_connection(config)
    cur = conn.cursor()

    try:
        cur.execute("""
            SELECT
                c.id,
                c.name,
                c.created_at::date AS conversation_date,
                COALESCE(c.source, 'claude-ai') AS source,
                (
                    SELECT a.abstract
                    FROM memory.segments s
                    JOIN memory.abstracts a ON a.segment_id = s.id
                    WHERE s.conversation_id = c.id
                    ORDER BY s.segment_index
                    LIMIT 1
                ) AS first_abstract
            FROM archive.conversations c
            WHERE c.created_at >= %s
            ORDER BY c.created_at DESC
            LIMIT %s
        """, (str(cutoff), limit))

        return [
            {
                "date": str(row[2]),
                "name": row[1],
                "source": row[3],
                "abstract": row[4],
            }
            for row in cur.fetchall()
        ]

    finally:
        cur.close()
        conn.close()


def _get_own_recent_thoughts(config: dict, person_id: int, days: int) -> list[dict]:
    """Fetch EI's own journal entries from recent days.

    Returns empty list until the journal table exists (Phase 1.1).
    This allows session_start to work before journaling is built.
    """
    conn = get_connection(config)
    cur = conn.cursor()

    try:
        # Check if journal table exists yet
        cur.execute("""
            SELECT EXISTS (
                SELECT 1 FROM information_schema.tables
                WHERE table_schema = 'memory' AND table_name = 'journal'
            )
        """)
        if not cur.fetchone()[0]:
            return []

        cutoff = date.today() - timedelta(days=days)
        cur.execute("""
            SELECT session_date, entry_type, title, body
            FROM memory.journal
            WHERE person_id = %s AND session_date >= %s
            ORDER BY created_at DESC
            LIMIT 10
        """, (person_id, str(cutoff)))

        return [
            {
                "date": str(row[0]),
                "type": row[1],
                "title": row[2],
                "body": row[3],
            }
            for row in cur.fetchall()
        ]

    finally:
        cur.close()
        conn.close()
```

**Step 4: Run tests to verify they pass**

Run on VPS:
```bash
cd /home/claude/projects/cognitive-core
python3 -m pytest tests/test_context.py -v
```
Expected: 4 PASS

**Step 5: Commit**

```bash
git add core/context.py tests/test_context.py
git commit -m "feat: session context assembly — the EI waking up"
```

---

### Task 5: Register session_start as MCP tool

**Files:**
- Modify: `cognitive-core/server.py`

**Step 1: Update the server test**

Add to `tests/test_server.py`:

```python
def test_server_has_session_start_tool():
    tools = mcp._tool_manager._tools
    assert "session_start" in set(tools.keys())
```

**Step 2: Run test to verify it fails**

Run on VPS:
```bash
cd /home/claude/projects/cognitive-core
python3 -m pytest tests/test_server.py::test_server_has_session_start_tool -v
```
Expected: FAIL

**Step 3: Add session_start tool to server.py**

Add after the migrated tools section:

```python
from core.context import session_start as _session_start

# =============================================================================
# New tools — Phase 1
# =============================================================================

@mcp.tool()
def session_start(
    person_id: int = 0,
    topic_hint: str | None = None,
    days: int = 0,
) -> dict:
    """Assemble context for session start — the EI waking up.

    Call at the beginning of a session to get a briefing with recent
    conversational context, identity awareness, and the EI's own
    recent thoughts. Optionally pass a topic hint to include
    targeted memory recall.

    Args:
        person_id: Who is this session with (0 = default from config)
        topic_hint: Optional topic to include targeted memory recall
        days: How many days of recent conversations (0 = config default)
    """
    return _session_start(CONFIG, person_id=person_id, topic_hint=topic_hint, days=days)
```

**Step 4: Run all tests**

Run on VPS:
```bash
cd /home/claude/projects/cognitive-core
python3 -m pytest tests/ -v
```
Expected: ALL PASS

**Step 5: Commit**

```bash
git add server.py tests/test_server.py
git commit -m "feat: register session_start as MCP tool"
```

---

### Task 6: End-to-end smoke test

**Files:**
- Create: `cognitive-core/tests/test_smoke.py`

**Step 1: Write comprehensive smoke test**

```python
#!/usr/bin/env python3
"""End-to-end smoke test — runs all tools and prints results."""
import sys
import os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from server import memory_search, identity_recall, memory_context, session_start


def main():
    print("=" * 60)
    print("SMOKE TEST: cognitive-core")
    print("=" * 60)

    print("\n1. memory_search")
    results = memory_search(query="knowledge pipeline architecture")
    print(f"   Results: {len(results)}")
    for r in results[:2]:
        print(f"   [{r['similarity']}] {r['topic']}")

    print("\n2. identity_recall")
    result = identity_recall(person_id=1)
    print(f"   Person: {result['person']}")
    print(f"   Observations: {result['observation_count']}")
    print(f"   Relationships: {result['relationship_count']}")

    print("\n3. memory_context")
    ctx = memory_context(topic="Aegis architecture")
    print(f"   Topic: {ctx['topic']}")
    print(f"   Segments: {ctx['stats']['total_matching_segments']}")

    print("\n4. session_start (no topic hint)")
    briefing = session_start(person_id=1)
    print(f"   Person: {briefing['person']}")
    print(f"   Date: {briefing['briefing_date']}")
    print(f"   Recent conversations: {len(briefing['recent_conversations'])}")
    print(f"   Observations: {len(briefing['identity']['key_observations'])}")
    print(f"   Relationships: {len(briefing['identity']['relationship'])}")
    print(f"   Own thoughts: {len(briefing['own_recent_thoughts'])}")
    print(f"   Topic context: {briefing['topic_context']}")

    print("\n5. session_start (with topic hint)")
    briefing2 = session_start(person_id=1, topic_hint="cognitive architecture")
    print(f"   Topic context items: {len(briefing2['topic_context'] or [])}")
    if briefing2['topic_context']:
        t = briefing2['topic_context'][0]
        print(f"   Top: [{t['similarity']}] {t['topic']}")

    print("\n" + "=" * 60)
    print("ALL SMOKE TESTS PASSED")
    print("=" * 60)


if __name__ == "__main__":
    main()
```

**Step 2: Run the smoke test**

Run on VPS:
```bash
cd /home/claude/projects/cognitive-core
python3 tests/test_smoke.py
```
Expected: All 5 sections print results, ends with "ALL SMOKE TESTS PASSED".

**Step 3: Commit**

```bash
git add tests/test_smoke.py
git commit -m "test: end-to-end smoke test for all tools"
```

---

### Task 7: Update Claude Code MCP config and verify

**Step 1: Update the MCP server path in Claude Code config**

The memory-server MCP is configured in `~/.claude.json` on John's Mac:

```json
"memory-server": {
    "type": "stdio",
    "command": "ssh",
    "args": [
        "aegis",
        "cd ~/Projects/memory-server && python3 server.py"
    ],
    "env": {}
}
```

Update the args to point to cognitive-core:

```json
"memory-server": {
    "type": "stdio",
    "command": "ssh",
    "args": [
        "aegis",
        "cd ~/projects/cognitive-core && python3 server.py"
    ],
    "env": {}
}
```

Note: The server name in config.yaml is "cognitive-core" but the MCP server key
in Claude Code config stays "memory-server" for now to avoid breaking anything.
The key name can be updated separately.

**Step 2: Restart Claude Code and verify tools are available**

Start a new Claude Code session. The deferred tools should include:
- `mcp__memory-server__memory_search`
- `mcp__memory-server__identity_recall`
- `mcp__memory-server__memory_context`
- `mcp__memory-server__session_start` (new)

**Step 3: Test session_start from Claude Code**

Call the `session_start` tool and verify it returns the expected briefing structure.

**Step 4: Commit the config change**

This is a local Mac file change — no git commit needed on VPS.

---

### Task 8: Final cleanup and documentation

**Step 1: Run all tests one final time**

Run on VPS:
```bash
cd /home/claude/projects/cognitive-core
python3 -m pytest tests/ -v
```
Expected: ALL PASS

**Step 2: Verify old memory-server still works (backwards compatibility)**

The old memory-server at `/home/claude/projects/chronicle/memory-server/` should
still be runnable independently. It is not modified by any of these changes.
Verify:

```bash
cd /home/claude/projects/chronicle/memory-server
python3 -c "from server import memory_search; print('OK:', len(memory_search(query='test')))"
```

**Step 3: Commit any remaining changes**

```bash
cd /home/claude/projects/cognitive-core
git add -A
git status
# Only commit if there are uncommitted changes
git commit -m "chore: final cleanup for Phase 1.2 deployment"
```

**Step 4: Update symlink (optional)**

If `~/Projects/memory-server` is symlinked and other scripts reference it,
consider updating or adding a symlink:

```bash
# Only if needed — check what ~/Projects/memory-server points to first
ls -la ~/Projects/memory-server
```

---

## Summary

| Task | What | Commit message |
|------|------|----------------|
| 1 | Scaffold + migrate db/embeddings | `scaffold: project structure with migrated db and embeddings modules` |
| 2 | Migrate search tools to core/ | `feat: migrate search tools from memory-server to core/search` |
| 3 | MCP server with existing tools | `feat: MCP server with migrated search tools` |
| 4 | Session context assembly | `feat: session context assembly — the EI waking up` |
| 5 | Register session_start tool | `feat: register session_start as MCP tool` |
| 6 | End-to-end smoke test | `test: end-to-end smoke test for all tools` |
| 7 | Update Claude Code config | (local config change) |
| 8 | Final cleanup + verification | `chore: final cleanup for Phase 1.2 deployment` |
