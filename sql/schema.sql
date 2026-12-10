CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS teams (
  id SERIAL PRIMARY KEY, name TEXT UNIQUE NOT NULL, specialties TEXT[] NOT NULL DEFAULT '{}');

CREATE TABLE IF NOT EXISTS engineers (
  id SERIAL PRIMARY KEY, name TEXT NOT NULL, team_id INT REFERENCES teams(id),
  skills TEXT[] NOT NULL DEFAULT '{}', on_call BOOLEAN NOT NULL DEFAULT FALSE,
  email TEXT, role TEXT NOT NULL DEFAULT 'engineer');   -- engineer | lead | manager

CREATE TABLE IF NOT EXISTS incidents (
  id SERIAL PRIMARY KEY, title TEXT NOT NULL, description TEXT NOT NULL, resolution_notes TEXT,
  category TEXT, db_engine TEXT, environment TEXT NOT NULL DEFAULT 'production',
  severity TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'open', affected_users INT NOT NULL DEFAULT 0,
  team_id INT REFERENCES teams(id), initial_assignee_id INT REFERENCES engineers(id),
  source TEXT NOT NULL DEFAULT 'manual',                 -- manual | monitoring | simulation
  created_at TIMESTAMPTZ NOT NULL, resolved_at TIMESTAMPTZ, sla_deadline TIMESTAMPTZ NOT NULL);

CREATE TABLE IF NOT EXISTS incident_events (
  id SERIAL PRIMARY KEY, incident_id INT NOT NULL REFERENCES incidents(id) ON DELETE CASCADE,
  event_type TEXT NOT NULL,      -- created | status_change | assignment | ack
  from_status TEXT, to_status TEXT, at TIMESTAMPTZ NOT NULL);
CREATE INDEX IF NOT EXISTS ix_events_incident ON incident_events(incident_id, at);
CREATE INDEX IF NOT EXISTS ix_incidents_created ON incidents(created_at);

-- live monitoring ---------------------------------------------------------
CREATE TABLE IF NOT EXISTS metric_samples (
  ts TIMESTAMPTZ NOT NULL, target TEXT NOT NULL, metric TEXT NOT NULL, value DOUBLE PRECISION NOT NULL);
CREATE INDEX IF NOT EXISTS ix_samples ON metric_samples(target, metric, ts DESC);

CREATE TABLE IF NOT EXISTS anomalies (
  id SERIAL PRIMARY KEY, target TEXT NOT NULL, metric TEXT NOT NULL,
  detected_at TIMESTAMPTZ NOT NULL DEFAULT now(), last_seen TIMESTAMPTZ NOT NULL DEFAULT now(), cleared_at TIMESTAMPTZ,
  status TEXT NOT NULL DEFAULT 'open',                   -- open | cleared
  value DOUBLE PRECISION, baseline DOUBLE PRECISION, score DOUBLE PRECISION, kind TEXT, reason TEXT,
  evidence JSONB NOT NULL DEFAULT '{}', incident_id INT REFERENCES incidents(id) ON DELETE CASCADE);

CREATE TABLE IF NOT EXISTS rca_reports (
  id SERIAL PRIMARY KEY, incident_id INT REFERENCES incidents(id) ON DELETE CASCADE, anomaly_id INT,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(), hypotheses JSONB NOT NULL, evidence JSONB, narrative TEXT);

-- escalation / notifications / postmortems / audit ------------------------
CREATE TABLE IF NOT EXISTS escalations (
  id SERIAL PRIMARY KEY, incident_id INT NOT NULL REFERENCES incidents(id) ON DELETE CASCADE,
  level INT NOT NULL, reason TEXT, at TIMESTAMPTZ NOT NULL DEFAULT now());

CREATE TABLE IF NOT EXISTS notifications (
  id SERIAL PRIMARY KEY, incident_id INT REFERENCES incidents(id) ON DELETE CASCADE, level INT,
  channel TEXT NOT NULL, recipient TEXT, subject TEXT, body TEXT,
  status TEXT NOT NULL, error TEXT, at TIMESTAMPTZ NOT NULL DEFAULT now());

CREATE TABLE IF NOT EXISTS postmortems (
  incident_id INT PRIMARY KEY REFERENCES incidents(id) ON DELETE CASCADE,
  markdown TEXT NOT NULL, facts JSONB NOT NULL, generated_at TIMESTAMPTZ NOT NULL DEFAULT now());

CREATE TABLE IF NOT EXISTS audit_log (
  id BIGSERIAL PRIMARY KEY, at TIMESTAMPTZ NOT NULL DEFAULT now(), actor TEXT NOT NULL,
  action TEXT NOT NULL, entity TEXT, entity_id TEXT, details JSONB NOT NULL DEFAULT '{}');
CREATE INDEX IF NOT EXISTS ix_audit_at ON audit_log(at DESC);
