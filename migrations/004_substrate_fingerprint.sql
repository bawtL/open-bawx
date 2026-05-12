-- =============================================================================
-- 004_substrate_fingerprint.sql
--
-- Substrate fingerprinting at the archive layer — every message records the
-- specific provider/model/variant/interface/configuration that produced it.
-- Enables what we call "muscle memory": the EI's accumulated experience of
-- how each substrate behaves, propagated through Chronicle's derivative
-- layers via FK inheritance.
--
-- Why this matters: the EI is model-agnostic in principle (Chronicle persists
-- across model swaps), but the *texture* of memories is substrate-specific.
-- A memory made on Sonnet 4.6 reads differently than one made on Opus 4.7.
-- Without recording the substrate, that distinction is lost — and Phase 3
-- (family-specific lightweight models trained on the Chronicle for retrieval
-- routing) cannot learn the cross-substrate predictive model that lets an EI
-- adapt imperceptibly to a new substrate on first contact.
--
-- Reference: Aegis decision "Muscle memory — substrate fingerprint at every
-- Chronicle layer" (session 2026-05-12).
-- =============================================================================


CREATE SCHEMA IF NOT EXISTS substrate;


-- ---------------------------------------------------------------------------
-- substrate.providers — the organizations that produce model substrates
-- ---------------------------------------------------------------------------
CREATE TABLE substrate.providers (
    id            serial PRIMARY KEY,
    name          text NOT NULL UNIQUE,
    homepage      text,
    notes         text,
    created_at    timestamp with time zone NOT NULL DEFAULT now()
);

COMMENT ON TABLE substrate.providers IS
    'Organizations producing model substrates (Anthropic, OpenAI, Google, xAI, Meta, etc.). Coarsest-grained classification of a substrate fingerprint.';


-- ---------------------------------------------------------------------------
-- substrate.models — a specific (provider, family, name, variant) tuple
-- ---------------------------------------------------------------------------
CREATE TABLE substrate.models (
    id              serial PRIMARY KEY,
    provider_id     integer NOT NULL REFERENCES substrate.providers(id) ON DELETE RESTRICT,
    family          text NOT NULL,               -- Claude, GPT, Gemini, Grok, Llama, Gemma
    name            text NOT NULL,               -- Sonnet, Opus, Haiku, o3, 2.5-Pro
    variant         text,                        -- 4.6, 4.7, 5
    full_id         text NOT NULL UNIQUE,        -- claude-opus-4-7-20260512
    capability_tier text,                        -- flagship | mid | fast | embedding
    released_at    date,
    metadata        jsonb,
    created_at     timestamp with time zone NOT NULL DEFAULT now()
);

CREATE INDEX substrate_models_provider_family_idx ON substrate.models(provider_id, family);
CREATE INDEX substrate_models_capability_idx ON substrate.models(capability_tier);

COMMENT ON TABLE substrate.models IS
    'A specific model release. Every (provider, family, name, variant, release-date) combination is a row. full_id is the canonical version string used by the provider.';


-- ---------------------------------------------------------------------------
-- substrate.sessions — a specific deployment context: model + interface +
-- system prompt + sampling params + tool loadout + MCP loadout
--
-- Every archive.messages row points to a substrate.sessions row. Two messages
-- with identical (model, interface, system_prompt_hash, sampling_params,
-- tool_loadout, mcp_loadout, geo) belong to the same session.
-- ---------------------------------------------------------------------------
CREATE TABLE substrate.sessions (
    id                    serial PRIMARY KEY,
    model_id              integer NOT NULL REFERENCES substrate.models(id) ON DELETE RESTRICT,
    interface             text NOT NULL,         -- claude-code | claude-ai | claude-desktop | api | nanoclaw | hermes | openclaw | codex | opencode | other
    system_prompt_hash    text,                  -- sha256 of effective system prompt; null if unknown
    system_prompt_version text,                  -- human-readable version tag if available
    sampling_params       jsonb,                 -- {temperature, top_p, top_k, max_tokens, ...}
    tool_loadout          jsonb,                 -- list of tool names available in this session
    mcp_loadout           jsonb,                 -- list of MCP servers connected in this session
    geo                   text,                  -- deployment region or 'local'
    session_phase         text,                  -- fresh | mid-thread | post-compaction | resumed
    started_at            timestamp with time zone NOT NULL,
    ended_at              timestamp with time zone,
    notes                 text,
    metadata              jsonb,
    created_at            timestamp with time zone NOT NULL DEFAULT now()
);

CREATE INDEX substrate_sessions_model_idx ON substrate.sessions(model_id);
CREATE INDEX substrate_sessions_interface_idx ON substrate.sessions(interface);
CREATE INDEX substrate_sessions_started_idx ON substrate.sessions(started_at DESC);

COMMENT ON TABLE substrate.sessions IS
    'A specific deployment context. Two messages with the same (model_id, interface, system_prompt_hash, sampling_params, tool_loadout, mcp_loadout, geo) belong to the same session. Every archive.messages row links to exactly one substrate.sessions row.';


-- ---------------------------------------------------------------------------
-- Wire substrate.sessions into archive.messages
--
-- Nullable for backward compatibility: legacy messages have substrate_session_id
-- NULL and are interpreted as 'substrate unknown'. New messages MUST populate.
-- ---------------------------------------------------------------------------
ALTER TABLE archive.messages
    ADD COLUMN substrate_session_id integer REFERENCES substrate.sessions(id) ON DELETE SET NULL;

CREATE INDEX archive_messages_substrate_idx ON archive.messages(substrate_session_id);

COMMENT ON COLUMN archive.messages.substrate_session_id IS
    'The substrate.sessions row capturing the provider/model/interface/configuration under which this message was produced. NULL for legacy messages predating the substrate-fingerprint schema. New ingestion MUST populate this.';


-- ---------------------------------------------------------------------------
-- Provider and model seeds — known substrates active in the bawtL ecosystem
-- ---------------------------------------------------------------------------
INSERT INTO substrate.providers (name, homepage, notes) VALUES
    ('Anthropic', 'https://anthropic.com', 'Claude family. Default for the Claude EI.'),
    ('OpenAI', 'https://openai.com', 'GPT family. Default for the Sam EI.'),
    ('Google DeepMind', 'https://deepmind.google', 'Gemini and Gemma families. Default for the Gemini EI; Gemma local for the Gemma EI.'),
    ('xAI', 'https://x.ai', 'Grok family.'),
    ('Meta', 'https://ai.meta.com', 'Llama family.')
ON CONFLICT (name) DO NOTHING;

-- Seed currently-active Claude models the bawX deployment knows about.
-- Additional models can be added by inserting new rows; do not edit existing ones.
INSERT INTO substrate.models (provider_id, family, name, variant, full_id, capability_tier, released_at, metadata) VALUES
    ((SELECT id FROM substrate.providers WHERE name = 'Anthropic'),
     'Claude', 'Sonnet', '4.6', 'claude-sonnet-4-6', 'mid',  NULL, '{"context_window": 200000}'::jsonb),
    ((SELECT id FROM substrate.providers WHERE name = 'Anthropic'),
     'Claude', 'Opus',   '4.7', 'claude-opus-4-7',   'flagship', NULL, '{"context_window": 200000}'::jsonb),
    ((SELECT id FROM substrate.providers WHERE name = 'Anthropic'),
     'Claude', 'Haiku',  '4.5', 'claude-haiku-4-5-20251001', 'fast', '2025-10-01'::date, NULL)
ON CONFLICT (full_id) DO NOTHING;


-- ---------------------------------------------------------------------------
-- Forward note for downstream layers
--
-- Segments, abstracts, embeddings, observations, and observation_evidence rows
-- inherit substrate provenance through their FK chain back to archive.messages
-- (via segment.start_message / end_message, then to archive.messages.substrate_session_id).
-- No additional columns required on those layers at this time. If query
-- performance demands it later, substrate_session_id can be denormalised onto
-- memory.embeddings (already denormalised: conversation_date) in a future
-- migration.
-- ---------------------------------------------------------------------------

-- =============================================================================
-- End of 004_substrate_fingerprint.sql
-- =============================================================================
