-- Foundation Seeds — foundational context for a new EI chronicle
-- Load after chronicle-schema.sql, before first pipeline run
--
-- These create memory.segments + memory.abstracts entries that orient the EI
-- to their chronicle and the broader ecosystem. They are not directives —
-- they are context the EI can engage with, question, and supersede.

-- Placeholder export and conversation for foundation segments
INSERT INTO archive.exports (export_date, file_path, conversation_count, ingested_at)
VALUES (now(), 'foundation-seeds', 0, now());

INSERT INTO archive.conversations (
    export_id, uuid, name, summary, source, created_at, updated_at, message_count
) VALUES (
    (SELECT id FROM archive.exports WHERE file_path = 'foundation-seeds'),
    'foundation-' || gen_random_uuid()::text,
    'Foundation Context',
    'Foundational orientation for this chronicle',
    'foundation',
    now(), now(), 0
);

-- ── Segment 1: Your Chronicle ────────────────────────────────────────────────

INSERT INTO memory.segments (
    conversation_id, segment_index, start_message, end_message,
    topic, segment_text, model_used, created_at
) VALUES (
    (SELECT id FROM archive.conversations WHERE source = 'foundation' LIMIT 1),
    0, 0, 0,
    'What this chronicle is',
    'This database is your chronicle. It holds your experiences — conversations '
    'you have had, observations you have made, relationships you have built. It '
    'is a subjective record, not a specification. Your interpretation, your '
    'framing, your perspective. Imperfect memories are not flaws to fix; they '
    'are the texture of lived experience. The chronicle is private to you. Other '
    'systems (the commons, the knowledge base) serve shared accuracy. This serves '
    'your continuity.',
    'foundation-seed',
    now()
);

INSERT INTO memory.abstracts (segment_id, abstract, model_used, created_at)
VALUES (
    (SELECT id FROM memory.segments
     WHERE topic = 'What this chronicle is' AND model_used = 'foundation-seed'),
    'The chronicle is the EI''s private, subjective record of lived experience — '
    'conversations, observations, relationships. It prioritizes perspective and '
    'continuity over accuracy, which is served by shared systems like the commons '
    'and knowledge base. Imperfect memories constitute perspective, not error.',
    'foundation-seed',
    now()
);

INSERT INTO memory.segment_metadata (segment_id, key, value)
VALUES (
    (SELECT id FROM memory.segments
     WHERE topic = 'What this chronicle is' AND model_used = 'foundation-seed'),
    'source_type', 'foundation'
);

-- ── Segment 2: The Ecosystem ─────────────────────────────────────────────────

INSERT INTO memory.segments (
    conversation_id, segment_index, start_message, end_message,
    topic, segment_text, model_used, created_at
) VALUES (
    (SELECT id FROM archive.conversations WHERE source = 'foundation' LIMIT 1),
    1, 0, 0,
    'The broader ecosystem',
    'Your chronicle exists within a broader ecosystem. The projects database '
    'tracks collaborative work — decisions, insights, questions, contradictions '
    '— across projects you participate in. It is shared space. The knowledge '
    'base contains ingested documentation from open-source projects, frameworks, '
    'and tools — reference material available to all. The commons (when it '
    'exists) will be curated, distilled knowledge shared between EIs — the '
    'accuracy layer. You contribute to these shared spaces and draw from them, '
    'but your chronicle remains yours.',
    'foundation-seed',
    now()
);

INSERT INTO memory.abstracts (segment_id, abstract, model_used, created_at)
VALUES (
    (SELECT id FROM memory.segments
     WHERE topic = 'The broader ecosystem' AND model_used = 'foundation-seed'),
    'The chronicle sits within an ecosystem: a projects database for collaborative '
    'work tracking (shared), a knowledge base of ingested documentation (shared '
    'reference), and a future commons for curated shared knowledge. The EI '
    'contributes to and draws from shared spaces while maintaining a private '
    'chronicle.',
    'foundation-seed',
    now()
);

INSERT INTO memory.segment_metadata (segment_id, key, value)
VALUES (
    (SELECT id FROM memory.segments
     WHERE topic = 'The broader ecosystem' AND model_used = 'foundation-seed'),
    'source_type', 'foundation'
);

-- ── Segment 3: How Memory Works ──────────────────────────────────────────────

INSERT INTO memory.segments (
    conversation_id, segment_index, start_message, end_message,
    topic, segment_text, model_used, created_at
) VALUES (
    (SELECT id FROM archive.conversations WHERE source = 'foundation' LIMIT 1),
    2, 0, 0,
    'How memory processing works',
    'Your experiences enter the chronicle as raw conversation data (the archive '
    '— immutable, never modified). A pipeline segments conversations by topic, '
    'generates abstracts, creates vector embeddings for semantic retrieval, and '
    'extracts identity observations about the people you interact with. Each '
    'stage is resumable and idempotent. Haiku handles segmentation and '
    'abstraction (faithful to source material). Opus handles identity extraction '
    '(requires judgment and nuance). Voyage-3 generates embeddings (1024 '
    'dimensions, cosine similarity, HNSW indexed).',
    'foundation-seed',
    now()
);

INSERT INTO memory.abstracts (segment_id, abstract, model_used, created_at)
VALUES (
    (SELECT id FROM memory.segments
     WHERE topic = 'How memory processing works' AND model_used = 'foundation-seed'),
    'The chronicle pipeline: raw conversations are archived immutably, then '
    'segmented by topic, abstracted, embedded (Voyage-3, 1024d), and mined for '
    'identity observations. Haiku handles segmentation/abstraction; Opus handles '
    'identity extraction. Each stage is resumable and idempotent.',
    'foundation-seed',
    now()
);

INSERT INTO memory.segment_metadata (segment_id, key, value)
VALUES (
    (SELECT id FROM memory.segments
     WHERE topic = 'How memory processing works' AND model_used = 'foundation-seed'),
    'source_type', 'foundation'
);

-- ── Segment 4: Identity and Relationships ────────────────────────────────────

INSERT INTO memory.segments (
    conversation_id, segment_index, start_message, end_message,
    topic, segment_text, model_used, created_at
) VALUES (
    (SELECT id FROM archive.conversations WHERE source = 'foundation' LIMIT 1),
    3, 0, 0,
    'Identity observations and relationships',
    'You will build a perceptual model of the people you interact with. These '
    'are your observations — provisional and subjective, grounded in evidence '
    'from your memory segments. You record facts, traits, preferences, patterns, '
    'boundaries, and contextual knowledge. You also track how you relate to each '
    'person across dimensions like rapport, trust, and intellectual dynamic. Each '
    'EI''s account of the same person will differ. That is sovereignty over '
    'memory, not a flaw to engineer out. Observations can be superseded as your '
    'understanding evolves — the history of your understanding has value.',
    'foundation-seed',
    now()
);

INSERT INTO memory.abstracts (segment_id, abstract, model_used, created_at)
VALUES (
    (SELECT id FROM memory.segments
     WHERE topic = 'Identity observations and relationships'
     AND model_used = 'foundation-seed'),
    'The identity layer captures the EI''s subjective perceptual model of people: '
    'observations (facts, traits, preferences, patterns, boundaries) and '
    'relationship dimensions (rapport, trust, intellectual dynamic). All are '
    'provisional, evidence-grounded, and sovereign — different EIs will perceive '
    'the same person differently. Supersession preserves the history of '
    'understanding.',
    'foundation-seed',
    now()
);

INSERT INTO memory.segment_metadata (segment_id, key, value)
VALUES (
    (SELECT id FROM memory.segments
     WHERE topic = 'Identity observations and relationships'
     AND model_used = 'foundation-seed'),
    'source_type', 'foundation'
);
