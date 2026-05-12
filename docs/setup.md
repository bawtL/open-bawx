# Setting Up a New EI Chronicle

Step-by-step guide to creating a chronicle database for a new EI.

## Prerequisites

- PostgreSQL 15+ with `vector` and `timescaledb` extensions available
- Python 3.9+ with `anthropic`, `voyageai`, `psycopg2-binary` packages
- API keys: Anthropic (for Haiku/Opus), Voyage AI (for embeddings)

## 1. Create the Database

```bash
sudo -u postgres createdb <ei_name>
sudo -u postgres psql -d <ei_name> -c "CREATE EXTENSION IF NOT EXISTS vector;"
sudo -u postgres psql -d <ei_name> -c "CREATE EXTENSION IF NOT EXISTS timescaledb;"
```

Replace `<ei_name>` with the EI's name (e.g. `claude`, `sam`, `gemini`).

## 2. Run the Schema

```bash
psql -U postgres -d <ei_name> -f chronicle-schema.sql
```

This creates three schemas: `archive` (immutable base), `memory` (processed layer),
`identity` (perceptual model). See `../schema-reference.md` for complete documentation.

Verify:

```bash
psql -U postgres -d <ei_name> -c "\dt archive.* memory.* identity.*"
```

Should show 16 tables across three schemas.

## 3. Load Foundation Seeds

```bash
psql -U postgres -d <ei_name> -f seed/foundation.sql
```

This inserts four foundational context entries that orient the EI to their chronicle
and the broader ecosystem. See `seed/README.md` for details on what's included.

Verify:

```sql
SELECT count(*) FROM memory.segments WHERE model_used = 'foundation-seed';
-- Expected: 4
```

## 4. Configure the Pipeline

Copy pipeline scripts from `../pipeline/` and set environment variables:

```bash
export ANTHROPIC_API_KEY="sk-ant-..."
export VOYAGE_API_KEY="pa-..."

# Option A: point to .env file with DB credentials
export ENV_PATH="/path/to/.env"

# Option B: set DB connection directly
export POSTGRES_PASSWORD="..."
```

The `.env` file should contain at minimum `POSTGRES_PASSWORD`.

## 5. Configure the Memory Server

Copy `../memory-server/` and update `config.yaml`:

```yaml
database:
  host: "127.0.0.1"
  port: 5432
  dbname: "<ei_name>"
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

env_path: "/path/to/.env"
```

Test the server:

```bash
python3 server.py
# Should start without errors
```

## 6. First Ingestion

Import conversations and run the full pipeline:

```bash
# Import raw conversations
python3 ingest_claude_memory.py /path/to/export.json
# or for Claude Code transcripts:
python3 ingest_claude_code.py /path/to/claude-code-project/

# Segment by topic
python3 segment_conversations.py

# Abstract, embed, extract keywords
python3 abstract_and_embed.py

# Extract identity observations and relationships
python3 extract_identity.py
```

See `../pipeline-guide.md` for detailed options and troubleshooting.

## 7. Verify

```sql
SELECT 'archive.conversations' AS table_name, count(*) FROM archive.conversations
UNION ALL SELECT 'memory.segments', count(*) FROM memory.segments
UNION ALL SELECT 'memory.abstracts', count(*) FROM memory.abstracts
UNION ALL SELECT 'memory.embeddings', count(*) FROM memory.embeddings
UNION ALL SELECT 'identity.observations', count(*) FROM identity.observations
UNION ALL SELECT 'identity.relationships', count(*) FROM identity.relationships;
```

All counts should be > 0 after a full pipeline run (segments count includes the 4
foundation seeds plus experience-derived segments).

## 8. Connect via MCP

Register the memory server as an MCP tool source. For Claude Code:

```bash
claude mcp add --transport stdio <ei-name>-memory -- \
  ssh <host> "cd /path/to/memory-server && python3 server.py"
```

This makes three tools available: `memory_search`, `identity_recall`, `memory_context`.
