-- migrations/003_privacy_tiers.sql
-- Privacy tier columns: 0=public, 1=personal, 2=sensitive, 3=sovereign

ALTER TABLE memory.segments ADD COLUMN privacy_tier INT NOT NULL DEFAULT 1;
ALTER TABLE identity.observations ADD COLUMN privacy_tier INT NOT NULL DEFAULT 1;
ALTER TABLE identity.relationships ADD COLUMN privacy_tier INT NOT NULL DEFAULT 1;
ALTER TABLE memory.journal ADD COLUMN privacy_tier INT NOT NULL DEFAULT 1;

CREATE INDEX idx_segments_privacy ON memory.segments (privacy_tier);
CREATE INDEX idx_observations_privacy ON identity.observations (privacy_tier);
CREATE INDEX idx_relationships_privacy ON identity.relationships (privacy_tier);
CREATE INDEX idx_journal_privacy ON memory.journal (privacy_tier);
