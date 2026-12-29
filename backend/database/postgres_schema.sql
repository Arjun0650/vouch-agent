-- Review-only PostgreSQL schema proposal for Vouch AI (do not execute directly).
-- Keeps AI-specific memory, profiles, quotas, and operational records separate
-- from the authoritative Vouch accounting ledger.

CREATE TABLE IF NOT EXISTS ai_business_profiles (
    business_id TEXT PRIMARY KEY,
    preferences_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    consent_revoked BOOLEAN NOT NULL DEFAULT FALSE,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS ai_project_records (
    id BIGSERIAL PRIMARY KEY,
    business_id TEXT NOT NULL,
    project_name TEXT NOT NULL,
    estimated_cost NUMERIC(18, 2) NOT NULL DEFAULT 0.00,
    actual_cost NUMERIC(18, 2),
    quoted_price NUMERIC(18, 2) NOT NULL DEFAULT 0.00,
    cost_breakdown_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    status TEXT NOT NULL DEFAULT 'planned',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (business_id, id)
);

CREATE TABLE IF NOT EXISTS ai_usage_quotas (
    business_id TEXT NOT NULL,
    usage_date DATE NOT NULL,
    request_count INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (business_id, usage_date)
);

CREATE TABLE IF NOT EXISTS ai_alert_log (
    id BIGSERIAL PRIMARY KEY,
    business_id TEXT NOT NULL,
    dedup_key TEXT NOT NULL,
    severity TEXT NOT NULL,
    category TEXT NOT NULL,
    message TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (business_id, dedup_key)
);

CREATE INDEX IF NOT EXISTS idx_ai_projects_business ON ai_project_records (business_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_ai_alerts_business ON ai_alert_log (business_id, created_at DESC);

-- Tenant isolation via Row-Level Security (RLS)
ALTER TABLE ai_business_profiles ENABLE ROW LEVEL SECURITY;
ALTER TABLE ai_project_records ENABLE ROW LEVEL SECURITY;
ALTER TABLE ai_usage_quotas ENABLE ROW LEVEL SECURITY;
ALTER TABLE ai_alert_log ENABLE ROW LEVEL SECURITY;
