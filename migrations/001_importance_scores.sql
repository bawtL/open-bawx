-- 001_importance_scores.sql
-- Multi-factor importance scoring for segments and observations

CREATE TABLE IF NOT EXISTS memory.importance_scores (
    id SERIAL PRIMARY KEY,
    entity_type TEXT NOT NULL CHECK (entity_type IN ('segment', 'observation')),
    entity_id INT NOT NULL,
    total_score FLOAT NOT NULL DEFAULT 0.0,
    factor_recency FLOAT,
    factor_emotional FLOAT,
    factor_usage FLOAT,
    factor_relationship FLOAT,
    factor_learning FLOAT,
    access_count INT DEFAULT 0,
    last_accessed TIMESTAMPTZ,
    last_scored TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (entity_type, entity_id)
);

CREATE INDEX IF NOT EXISTS idx_importance_entity ON memory.importance_scores (entity_type, entity_id);
CREATE INDEX IF NOT EXISTS idx_importance_total ON memory.importance_scores (entity_type, total_score DESC);
