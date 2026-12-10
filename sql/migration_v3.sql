-- For databases created with the earlier schema. Safe to re-run.
ALTER TABLE engineers ADD COLUMN IF NOT EXISTS email TEXT;
ALTER TABLE engineers ADD COLUMN IF NOT EXISTS role TEXT NOT NULL DEFAULT 'engineer';
ALTER TABLE incidents ADD COLUMN IF NOT EXISTS source TEXT NOT NULL DEFAULT 'manual';
-- then apply the CREATE TABLE IF NOT EXISTS statements from schema.sql (metric_samples ... audit_log):
--   docker compose exec -T db psql -U postgres -d incidents < sql/schema.sql
