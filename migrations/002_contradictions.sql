-- migrations/002_contradictions.sql
-- Observation embeddings for similarity search
CREATE TABLE IF NOT EXISTS identity.observation_embeddings (
    id SERIAL PRIMARY KEY,
    observation_id INT UNIQUE NOT NULL
        REFERENCES identity.observations(id) ON DELETE CASCADE,
    embedding vector(1024),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX idx_obs_embed_observation
    ON identity.observation_embeddings (observation_id);

-- Contradiction tracking
CREATE TABLE IF NOT EXISTS memory.contradictions (
    id SERIAL PRIMARY KEY,
    observation_a INT NOT NULL REFERENCES identity.observations(id),
    observation_b INT NOT NULL REFERENCES identity.observations(id),
    relationship TEXT NOT NULL
        CHECK (relationship IN ('contradicting', 'superseding', 'evolving', 'supporting', 'neutral')),
    confidence FLOAT NOT NULL,
    reasoning TEXT,
    status TEXT NOT NULL DEFAULT 'unresolved'
        CHECK (status IN ('unresolved', 'resolved', 'dismissed')),
    resolution TEXT,
    resolved_at TIMESTAMPTZ,
    detected_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    model_used TEXT,
    CHECK (observation_a < observation_b),
    UNIQUE (observation_a, observation_b)
);

CREATE INDEX idx_contradictions_status ON memory.contradictions (status);
CREATE INDEX idx_contradictions_obs_a ON memory.contradictions (observation_a);
CREATE INDEX idx_contradictions_obs_b ON memory.contradictions (observation_b);
