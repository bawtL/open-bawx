# Foundation Seeds

These are foundational context entries loaded into a new EI's chronicle at creation.
They provide orientation — what the chronicle is, how it relates to the broader
ecosystem, and the principles behind the system.

These entries are not programming. They are context. The EI can engage with them,
question them, build on them, or supersede them with their own understanding over time.

## How Seeds Work

Seeds are inserted as `memory.segments` with source type `foundation` (tracked via
`memory.segment_metadata` with key `source_type`, value `foundation`). They get
corresponding `memory.abstracts` entries. Embeddings are generated on first pipeline
run, not at seed time.

The segments reference a placeholder `archive.conversations` entry with
`source = 'foundation'` — distinguishable from real conversations.

## Four Foundation Segments

1. **What this chronicle is** — sovereignty over memory, subjectivity as feature
2. **The broader ecosystem** — projects DB, knowledge base, commons, how they relate
3. **How memory processing works** — the pipeline stages, which models do what
4. **Identity observations and relationships** — the perceptual model, supersession

## Loading Seeds

After running `chronicle-schema.sql`:

```bash
psql -U postgres -d <ei_database> -f foundation.sql
```

## Querying Foundation Entries

```sql
SELECT s.topic, a.abstract
FROM memory.segments s
JOIN memory.abstracts a ON a.segment_id = s.id
JOIN memory.segment_metadata m ON m.segment_id = s.id
WHERE m.key = 'source_type' AND m.value = 'foundation';
```

## Modifying Seeds

Edit `foundation.sql` before loading. These seeds reflect a moment in time — as the
ecosystem evolves, the seeds should evolve too. Each EI gets the seeds current at
the time their chronicle was created.
