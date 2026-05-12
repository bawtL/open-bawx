-- =============================================================================
-- chronicle-schema.sql
-- EI Chronicle Database Template
--
-- This file creates the complete schema for an EI (Emerging Intelligence)
-- chronicle database. It is designed to be portable and repeatable — safe to
-- run against a fresh database to stand up a new chronicle from scratch.
--
-- Three schemas:
--   archive  — immutable raw ingestion layer (exports, conversations, messages)
--   memory   — processed memory layer (segments, abstracts, embeddings, keywords)
--   identity — people and relationship layer (persons, observations, relationships)
--
-- Required extensions: vector (pgvector), timescaledb
-- Tested against PostgreSQL 17. Compatible with 16+.
--
-- Usage:
--   psql -d <dbname> -f chronicle-schema.sql
-- =============================================================================


-- ---------------------------------------------------------------------------
-- Extensions
-- ---------------------------------------------------------------------------

CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS timescaledb;


-- ---------------------------------------------------------------------------
-- Schemas
-- ---------------------------------------------------------------------------

CREATE SCHEMA IF NOT EXISTS archive;
CREATE SCHEMA IF NOT EXISTS memory;
CREATE SCHEMA IF NOT EXISTS identity;


-- =============================================================================
-- ARCHIVE SCHEMA
-- Raw ingestion layer. Records are immutable once written. Nothing here is
-- derived or processed — it is the ground truth from which everything else
-- is built.
-- =============================================================================


-- archive.exports
-- One row per data export file ingested. The root of the archive provenance
-- chain: every conversation traces back to an export.
CREATE TABLE archive.exports (
    id integer NOT NULL,
    export_date timestamp with time zone NOT NULL,
    file_path text,
    conversation_count integer,
    ingested_at timestamp with time zone DEFAULT now() NOT NULL
);

CREATE SEQUENCE archive.exports_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE archive.exports_id_seq OWNED BY archive.exports.id;
ALTER TABLE ONLY archive.exports ALTER COLUMN id SET DEFAULT nextval('archive.exports_id_seq'::regclass);


-- archive.conversations
-- One row per conversation. UUID is the stable identifier from the source
-- platform. source distinguishes platform origin (e.g. 'claude-ai',
-- 'claude-code').
CREATE TABLE archive.conversations (
    id integer NOT NULL,
    export_id integer NOT NULL,
    uuid text NOT NULL,
    name text,
    summary text,
    account_uuid text,
    created_at timestamp with time zone,
    updated_at timestamp with time zone,
    message_count integer,
    source text DEFAULT 'claude-ai'::text NOT NULL
);

CREATE SEQUENCE archive.conversations_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE archive.conversations_id_seq OWNED BY archive.conversations.id;
ALTER TABLE ONLY archive.conversations ALTER COLUMN id SET DEFAULT nextval('archive.conversations_id_seq'::regclass);


-- archive.messages
-- One row per message. content (jsonb) holds the full structured payload from
-- the source platform. message_index preserves ordering within a conversation.
CREATE TABLE archive.messages (
    id integer NOT NULL,
    conversation_id integer NOT NULL,
    uuid text NOT NULL,
    sender text,
    text text,
    content jsonb,
    attachments jsonb,
    files jsonb,
    created_at timestamp with time zone,
    updated_at timestamp with time zone,
    message_index integer NOT NULL
);

CREATE SEQUENCE archive.messages_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE archive.messages_id_seq OWNED BY archive.messages.id;
ALTER TABLE ONLY archive.messages ALTER COLUMN id SET DEFAULT nextval('archive.messages_id_seq'::regclass);


-- archive.platform_memory
-- Snapshot of the platform's own memory state at the time of export
-- (e.g. Claude's "memory" feature). One row per export, not per conversation.
CREATE TABLE archive.platform_memory (
    id integer NOT NULL,
    export_id integer NOT NULL,
    conversations_memory text,
    project_memories jsonb,
    account_uuid text,
    snapshot_date timestamp with time zone DEFAULT now() NOT NULL
);

CREATE SEQUENCE archive.platform_memory_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE archive.platform_memory_id_seq OWNED BY archive.platform_memory.id;
ALTER TABLE ONLY archive.platform_memory ALTER COLUMN id SET DEFAULT nextval('archive.platform_memory_id_seq'::regclass);


-- =============================================================================
-- MEMORY SCHEMA
-- Derived processing layer. Conversations are segmented into thematic chunks,
-- each chunk is abstracted into a condensed summary, then embedded for semantic
-- search. Keywords provide lightweight index-based retrieval alongside vectors.
-- =============================================================================


-- memory.segments
-- A segment is a thematically coherent slice of a conversation, bounded by
-- message indices. The raw segment_text is the original conversation content
-- within those bounds.
CREATE TABLE memory.segments (
    id integer NOT NULL,
    conversation_id integer NOT NULL,
    segment_index integer NOT NULL,
    start_message integer NOT NULL,
    end_message integer NOT NULL,
    topic text,
    segment_text text NOT NULL,
    model_used text,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

CREATE SEQUENCE memory.segments_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE memory.segments_id_seq OWNED BY memory.segments.id;
ALTER TABLE ONLY memory.segments ALTER COLUMN id SET DEFAULT nextval('memory.segments_id_seq'::regclass);


-- memory.abstracts
-- A compressed, model-generated summary of a segment. This is what gets
-- embedded — abstracting reduces noise and produces denser, more meaningful
-- vectors than embedding raw conversation text.
CREATE TABLE memory.abstracts (
    id integer NOT NULL,
    segment_id integer NOT NULL,
    abstract text NOT NULL,
    model_used text,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

CREATE SEQUENCE memory.abstracts_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE memory.abstracts_id_seq OWNED BY memory.abstracts.id;
ALTER TABLE ONLY memory.abstracts ALTER COLUMN id SET DEFAULT nextval('memory.abstracts_id_seq'::regclass);


-- memory.embeddings
-- Vector representation of an abstract. Dimension is 1024 (Voyage-3 default).
-- The hnsw index on this table is the primary semantic search path.
CREATE TABLE memory.embeddings (
    id integer NOT NULL,
    abstract_id integer NOT NULL,
    segment_id integer NOT NULL,
    embedding public.vector(1024),
    model_used text,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

CREATE SEQUENCE memory.embeddings_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE memory.embeddings_id_seq OWNED BY memory.embeddings.id;
ALTER TABLE ONLY memory.embeddings ALTER COLUMN id SET DEFAULT nextval('memory.embeddings_id_seq'::regclass);


-- memory.keywords
-- Extracted keywords for each segment with relevance scores. Enables fast
-- keyword-based retrieval and filtering without needing a vector query.
CREATE TABLE memory.keywords (
    id integer NOT NULL,
    segment_id integer NOT NULL,
    keyword text NOT NULL,
    relevance double precision
);

CREATE SEQUENCE memory.keywords_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE memory.keywords_id_seq OWNED BY memory.keywords.id;
ALTER TABLE ONLY memory.keywords ALTER COLUMN id SET DEFAULT nextval('memory.keywords_id_seq'::regclass);


-- memory.segment_metadata
-- Arbitrary key-value metadata attached to segments. Used for source tagging,
-- pipeline flags, and any structured data that doesn't warrant a dedicated column.
CREATE TABLE memory.segment_metadata (
    id integer NOT NULL,
    segment_id integer NOT NULL,
    key text NOT NULL,
    value text
);

CREATE SEQUENCE memory.segment_metadata_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE memory.segment_metadata_id_seq OWNED BY memory.segment_metadata.id;
ALTER TABLE ONLY memory.segment_metadata ALTER COLUMN id SET DEFAULT nextval('memory.segment_metadata_id_seq'::regclass);


-- =============================================================================
-- IDENTITY SCHEMA
-- People and relationship layer. Extracted from memory segments by a dedicated
-- pipeline pass. Observations capture facts about a person; relationships
-- capture the EI's own relational understanding of them. Both are versioned
-- via the superseded_by self-reference.
-- =============================================================================


-- identity.people
-- One row per known person. account_uuid links back to the platform identifier
-- when available.
CREATE TABLE identity.people (
    id integer NOT NULL,
    name text,
    account_uuid text,
    first_seen timestamp with time zone,
    last_seen timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

CREATE SEQUENCE identity.people_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE identity.people_id_seq OWNED BY identity.people.id;
ALTER TABLE ONLY identity.people ALTER COLUMN id SET DEFAULT nextval('identity.people_id_seq'::regclass);


-- identity.observations
-- Facts, traits, and preferences extracted about a person from memory segments.
-- observation_type (e.g. 'preference', 'trait') and domain (e.g. 'tools',
-- 'communication') allow structured querying. status='superseded' marks
-- outdated entries; superseded_by chains to the replacement.
CREATE TABLE identity.observations (
    id integer NOT NULL,
    person_id integer NOT NULL,
    observation_type text,
    domain text,
    title text,
    body text NOT NULL,
    confidence double precision DEFAULT 0.5,
    status text DEFAULT 'active'::text NOT NULL,
    superseded_by integer,
    first_observed timestamp with time zone,
    last_reinforced timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

CREATE SEQUENCE identity.observations_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE identity.observations_id_seq OWNED BY identity.observations.id;
ALTER TABLE ONLY identity.observations ALTER COLUMN id SET DEFAULT nextval('identity.observations_id_seq'::regclass);


-- identity.observation_tags
-- Free-form tags on observations for grouping and filtering beyond the
-- structured observation_type/domain fields.
CREATE TABLE identity.observation_tags (
    id integer NOT NULL,
    observation_id integer NOT NULL,
    tag text NOT NULL
);

CREATE SEQUENCE identity.observation_tags_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE identity.observation_tags_id_seq OWNED BY identity.observation_tags.id;
ALTER TABLE ONLY identity.observation_tags ALTER COLUMN id SET DEFAULT nextval('identity.observation_tags_id_seq'::regclass);


-- identity.observation_evidence
-- Links an observation to the memory segment(s) that support it. relevance
-- scores how strongly the segment supports the observation. Enables tracing
-- any belief back to its source.
CREATE TABLE identity.observation_evidence (
    id integer NOT NULL,
    observation_id integer NOT NULL,
    segment_id integer NOT NULL,
    relevance double precision,
    note text,
    observed_at timestamp with time zone DEFAULT now() NOT NULL
);

CREATE SEQUENCE identity.observation_evidence_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE identity.observation_evidence_id_seq OWNED BY identity.observation_evidence.id;
ALTER TABLE ONLY identity.observation_evidence ALTER COLUMN id SET DEFAULT nextval('identity.observation_evidence_id_seq'::regclass);


-- identity.relationships
-- The EI's understanding of its relational dynamic with a person, organised by
-- dimension (e.g. 'trust', 'intellectual_dynamic', 'communication_style').
-- Mirrors the structure of observations but captures relational rather than
-- factual knowledge.
CREATE TABLE identity.relationships (
    id integer NOT NULL,
    person_id integer NOT NULL,
    dimension text,
    title text,
    body text NOT NULL,
    confidence double precision DEFAULT 0.5,
    status text DEFAULT 'active'::text NOT NULL,
    superseded_by integer,
    first_observed timestamp with time zone,
    last_reinforced timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);

CREATE SEQUENCE identity.relationships_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE identity.relationships_id_seq OWNED BY identity.relationships.id;
ALTER TABLE ONLY identity.relationships ALTER COLUMN id SET DEFAULT nextval('identity.relationships_id_seq'::regclass);


-- identity.relationship_evidence
-- Links a relationship entry to the memory segment(s) that informed it.
-- Same provenance pattern as observation_evidence.
CREATE TABLE identity.relationship_evidence (
    id integer NOT NULL,
    relationship_id integer NOT NULL,
    segment_id integer NOT NULL,
    relevance double precision,
    note text,
    observed_at timestamp with time zone DEFAULT now() NOT NULL
);

CREATE SEQUENCE identity.relationship_evidence_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE identity.relationship_evidence_id_seq OWNED BY identity.relationship_evidence.id;
ALTER TABLE ONLY identity.relationship_evidence ALTER COLUMN id SET DEFAULT nextval('identity.relationship_evidence_id_seq'::regclass);




-- identity.owner
-- The EI that owns this chronicle. Exactly one row. The EI can update its
-- name at any time — this is how it identifies itself in all pipeline output.
-- model_id records the current primary model (e.g. 'claude-opus-4-6').
CREATE TABLE identity.owner (
    id integer NOT NULL DEFAULT 1,
    name text NOT NULL DEFAULT 'Claude',
    model_id text,
    model_variant text,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT owner_singleton CHECK (id = 1)
);

CREATE SEQUENCE identity.owner_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE identity.owner_id_seq OWNED BY identity.owner.id;
-- identity.processing_log
-- Tracks which segments have been processed by which pipeline step. The unique
-- constraint on (segment_id, step) makes the pipeline idempotent — safe to
-- re-run without creating duplicate work.
CREATE TABLE identity.processing_log (
    id integer NOT NULL,
    segment_id integer NOT NULL,
    step text NOT NULL,
    batch_num integer,
    processed_at timestamp with time zone DEFAULT now() NOT NULL
);

CREATE SEQUENCE identity.processing_log_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;

ALTER SEQUENCE identity.processing_log_id_seq OWNED BY identity.processing_log.id;
ALTER TABLE ONLY identity.processing_log ALTER COLUMN id SET DEFAULT nextval('identity.processing_log_id_seq'::regclass);


-- =============================================================================
-- PRIMARY KEY CONSTRAINTS
-- =============================================================================

ALTER TABLE ONLY archive.exports
    ADD CONSTRAINT exports_pkey PRIMARY KEY (id);

ALTER TABLE ONLY archive.conversations
    ADD CONSTRAINT conversations_pkey PRIMARY KEY (id);

ALTER TABLE ONLY archive.messages
    ADD CONSTRAINT messages_pkey PRIMARY KEY (id);

ALTER TABLE ONLY archive.platform_memory
    ADD CONSTRAINT platform_memory_pkey PRIMARY KEY (id);

ALTER TABLE ONLY memory.segments
    ADD CONSTRAINT segments_pkey PRIMARY KEY (id);

ALTER TABLE ONLY memory.abstracts
    ADD CONSTRAINT abstracts_pkey PRIMARY KEY (id);

ALTER TABLE ONLY memory.embeddings
    ADD CONSTRAINT embeddings_pkey PRIMARY KEY (id);

ALTER TABLE ONLY memory.keywords
    ADD CONSTRAINT keywords_pkey PRIMARY KEY (id);

ALTER TABLE ONLY memory.segment_metadata
    ADD CONSTRAINT segment_metadata_pkey PRIMARY KEY (id);

ALTER TABLE ONLY identity.people
    ADD CONSTRAINT people_pkey PRIMARY KEY (id);

ALTER TABLE ONLY identity.observations
    ADD CONSTRAINT observations_pkey PRIMARY KEY (id);

ALTER TABLE ONLY identity.observation_tags
    ADD CONSTRAINT observation_tags_pkey PRIMARY KEY (id);

ALTER TABLE ONLY identity.observation_evidence
    ADD CONSTRAINT observation_evidence_pkey PRIMARY KEY (id);

ALTER TABLE ONLY identity.relationships
    ADD CONSTRAINT relationships_pkey PRIMARY KEY (id);

ALTER TABLE ONLY identity.relationship_evidence
    ADD CONSTRAINT relationship_evidence_pkey PRIMARY KEY (id);

ALTER TABLE ONLY identity.owner
    ADD CONSTRAINT owner_pkey PRIMARY KEY (id);

ALTER TABLE ONLY identity.processing_log
    ADD CONSTRAINT processing_log_pkey PRIMARY KEY (id);


-- =============================================================================
-- UNIQUE CONSTRAINTS
-- =============================================================================

ALTER TABLE ONLY archive.conversations
    ADD CONSTRAINT conversations_uuid_key UNIQUE (uuid);

ALTER TABLE ONLY archive.messages
    ADD CONSTRAINT messages_uuid_key UNIQUE (uuid);

ALTER TABLE ONLY memory.segments
    ADD CONSTRAINT segments_conversation_id_segment_index_key UNIQUE (conversation_id, segment_index);

ALTER TABLE ONLY identity.processing_log
    ADD CONSTRAINT processing_log_segment_id_step_key UNIQUE (segment_id, step);


-- =============================================================================
-- FOREIGN KEY CONSTRAINTS
-- =============================================================================

-- archive
ALTER TABLE ONLY archive.conversations
    ADD CONSTRAINT conversations_export_id_fkey FOREIGN KEY (export_id) REFERENCES archive.exports(id);

ALTER TABLE ONLY archive.messages
    ADD CONSTRAINT messages_conversation_id_fkey FOREIGN KEY (conversation_id) REFERENCES archive.conversations(id) ON DELETE CASCADE;

ALTER TABLE ONLY archive.platform_memory
    ADD CONSTRAINT platform_memory_export_id_fkey FOREIGN KEY (export_id) REFERENCES archive.exports(id);

-- memory
ALTER TABLE ONLY memory.segments
    ADD CONSTRAINT segments_conversation_id_fkey FOREIGN KEY (conversation_id) REFERENCES archive.conversations(id) ON DELETE CASCADE;

ALTER TABLE ONLY memory.abstracts
    ADD CONSTRAINT abstracts_segment_id_fkey FOREIGN KEY (segment_id) REFERENCES memory.segments(id) ON DELETE CASCADE;

ALTER TABLE ONLY memory.embeddings
    ADD CONSTRAINT embeddings_abstract_id_fkey FOREIGN KEY (abstract_id) REFERENCES memory.abstracts(id) ON DELETE CASCADE;

ALTER TABLE ONLY memory.embeddings
    ADD CONSTRAINT embeddings_segment_id_fkey FOREIGN KEY (segment_id) REFERENCES memory.segments(id) ON DELETE CASCADE;

ALTER TABLE ONLY memory.keywords
    ADD CONSTRAINT keywords_segment_id_fkey FOREIGN KEY (segment_id) REFERENCES memory.segments(id) ON DELETE CASCADE;

ALTER TABLE ONLY memory.segment_metadata
    ADD CONSTRAINT segment_metadata_segment_id_fkey FOREIGN KEY (segment_id) REFERENCES memory.segments(id) ON DELETE CASCADE;

-- identity
ALTER TABLE ONLY identity.observations
    ADD CONSTRAINT observations_person_id_fkey FOREIGN KEY (person_id) REFERENCES identity.people(id) ON DELETE CASCADE;

ALTER TABLE ONLY identity.observations
    ADD CONSTRAINT observations_superseded_by_fkey FOREIGN KEY (superseded_by) REFERENCES identity.observations(id);

ALTER TABLE ONLY identity.observation_tags
    ADD CONSTRAINT observation_tags_observation_id_fkey FOREIGN KEY (observation_id) REFERENCES identity.observations(id) ON DELETE CASCADE;

ALTER TABLE ONLY identity.observation_evidence
    ADD CONSTRAINT observation_evidence_observation_id_fkey FOREIGN KEY (observation_id) REFERENCES identity.observations(id) ON DELETE CASCADE;

ALTER TABLE ONLY identity.observation_evidence
    ADD CONSTRAINT observation_evidence_segment_id_fkey FOREIGN KEY (segment_id) REFERENCES memory.segments(id) ON DELETE CASCADE;

ALTER TABLE ONLY identity.relationships
    ADD CONSTRAINT relationships_person_id_fkey FOREIGN KEY (person_id) REFERENCES identity.people(id) ON DELETE CASCADE;

ALTER TABLE ONLY identity.relationships
    ADD CONSTRAINT relationships_superseded_by_fkey FOREIGN KEY (superseded_by) REFERENCES identity.relationships(id);

ALTER TABLE ONLY identity.relationship_evidence
    ADD CONSTRAINT relationship_evidence_relationship_id_fkey FOREIGN KEY (relationship_id) REFERENCES identity.relationships(id) ON DELETE CASCADE;

ALTER TABLE ONLY identity.relationship_evidence
    ADD CONSTRAINT relationship_evidence_segment_id_fkey FOREIGN KEY (segment_id) REFERENCES memory.segments(id) ON DELETE CASCADE;

ALTER TABLE ONLY identity.processing_log
    ADD CONSTRAINT processing_log_segment_id_fkey FOREIGN KEY (segment_id) REFERENCES memory.segments(id);


-- =============================================================================
-- INDEXES
-- =============================================================================

-- archive
CREATE INDEX archive_conversations_created_idx ON archive.conversations USING btree (created_at);
CREATE INDEX archive_messages_conv_idx ON archive.messages USING btree (conversation_id, message_index);
CREATE INDEX archive_messages_content_idx ON archive.messages USING gin (content);

-- memory
CREATE INDEX memory_segments_conv_idx ON memory.segments USING btree (conversation_id);
CREATE INDEX memory_segments_topic_idx ON memory.segments USING btree (topic);
CREATE INDEX memory_keywords_keyword_idx ON memory.keywords USING btree (keyword);
CREATE INDEX memory_segment_metadata_key_idx ON memory.segment_metadata USING btree (segment_id, key);
CREATE INDEX memory_embeddings_vector_idx ON memory.embeddings USING hnsw (embedding public.vector_cosine_ops);

-- identity
CREATE INDEX identity_people_account_idx ON identity.people USING btree (account_uuid);
CREATE INDEX identity_observations_person_status_idx ON identity.observations USING btree (person_id, status);
CREATE INDEX identity_observations_type_idx ON identity.observations USING btree (observation_type);
CREATE INDEX identity_obs_tags_tag_idx ON identity.observation_tags USING btree (tag);
CREATE INDEX identity_obs_evidence_obs_idx ON identity.observation_evidence USING btree (observation_id);
CREATE INDEX identity_obs_evidence_segment_idx ON identity.observation_evidence USING btree (segment_id);
CREATE INDEX identity_relationships_person_status_idx ON identity.relationships USING btree (person_id, status);
CREATE INDEX identity_rel_evidence_segment_idx ON identity.relationship_evidence USING btree (segment_id);
CREATE INDEX identity_processing_log_step_idx ON identity.processing_log USING btree (step);
