-- REVIEW-ONLY PostgreSQL schema proposal for Vouch AI (do NOT execute directly).
-- Keeps AI-specific memory, profiles, quotas, alerts, and job state separate
-- from the authoritative Vouch accounting ledger.
-- Monetary fields use exact BIGINT minor units (e.g., paise for INR).

CREATE TABLE IF NOT EXISTS ai_schema_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS ai_business_profiles (
    business_id TEXT PRIMARY KEY,
    preferences_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    facts_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    cost_knowledge_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    customer_intel_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    consent_revoked BOOLEAN NOT NULL DEFAULT FALSE,
    consent_updated_at TIMESTAMPTZ,
    last_confirmed_at TIMESTAMPTZ,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS ai_profile_revisions (
    id BIGSERIAL PRIMARY KEY,
    business_id TEXT NOT NULL,
    section TEXT NOT NULL,
    field_key TEXT NOT NULL,
    old_value_json JSONB,
    new_value_json JSONB,
    source_type TEXT NOT NULL CHECK (source_type IN ('user_confirmed', 'system_verified', 'ai_suggested')),
    confirmed BOOLEAN NOT NULL DEFAULT FALSE,
    updated_by TEXT NOT NULL DEFAULT 'system',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS ai_project_estimates (
    id BIGSERIAL PRIMARY KEY,
    business_id TEXT NOT NULL,
    project_name TEXT NOT NULL,
    labour_minor BIGINT NOT NULL DEFAULT 0,
    materials_minor BIGINT NOT NULL DEFAULT 0,
    transportation_minor BIGINT NOT NULL DEFAULT 0,
    equipment_minor BIGINT NOT NULL DEFAULT 0,
    overhead_minor BIGINT NOT NULL DEFAULT 0,
    contingency_pct NUMERIC(6, 2) NOT NULL DEFAULT 10.00,
    estimated_cost_minor BIGINT NOT NULL DEFAULT 0,
    quoted_price_minor BIGINT NOT NULL DEFAULT 0,
    actual_cost_minor BIGINT,
    currency TEXT NOT NULL DEFAULT 'INR',
    status TEXT NOT NULL DEFAULT 'planned',
    source_type TEXT NOT NULL DEFAULT 'user_confirmed',
    confirmed BOOLEAN NOT NULL DEFAULT TRUE,
    last_confirmed_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (business_id, id)
);

CREATE TABLE IF NOT EXISTS ai_usage_quotas (
    business_id TEXT NOT NULL,
    portal TEXT NOT NULL DEFAULT 'business',
    usage_date DATE NOT NULL,
    request_count INTEGER NOT NULL DEFAULT 0 CHECK (request_count >= 0),
    daily_limit INTEGER NOT NULL DEFAULT 500 CHECK (daily_limit > 0),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (business_id, portal, usage_date)
);

CREATE TABLE IF NOT EXISTS ai_usage_events (
    id BIGSERIAL PRIMARY KEY,
    business_id TEXT NOT NULL,
    portal TEXT NOT NULL DEFAULT 'business',
    usage_date DATE NOT NULL,
    idempotency_key TEXT NOT NULL,
    model TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (business_id, idempotency_key)
);

CREATE TABLE IF NOT EXISTS ai_alerts (
    id BIGSERIAL PRIMARY KEY,
    business_id TEXT NOT NULL,
    dedup_key TEXT NOT NULL,
    severity TEXT NOT NULL,
    category TEXT NOT NULL,
    entity_ref TEXT NOT NULL DEFAULT '',
    message TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'acknowledged', 'resolved')),
    occurrences INTEGER NOT NULL DEFAULT 1 CHECK (occurrences >= 1),
    first_seen_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_seen_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    acknowledged_by TEXT,
    acknowledged_at TIMESTAMPTZ,
    resolved_by TEXT,
    resolved_at TIMESTAMPTZ,
    UNIQUE (business_id, dedup_key)
);

CREATE TABLE IF NOT EXISTS ai_jobs (
    id BIGSERIAL PRIMARY KEY,
    business_id TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    job_type TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'running', 'completed', 'failed', 'cancelled')),
    attempts INTEGER NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    max_retries INTEGER NOT NULL DEFAULT 2 CHECK (max_retries >= 0),
    owner_id TEXT,
    lease_expires_at TIMESTAMPTZ,
    next_retry_at TIMESTAMPTZ,
    consent_epoch INTEGER NOT NULL DEFAULT 0,
    cancelled_at TIMESTAMPTZ,
    last_error TEXT,
    result_json JSONB,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (business_id, idempotency_key)
);

CREATE TABLE IF NOT EXISTS ai_consent_records (
    business_id TEXT NOT NULL,
    scope TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('unknown', 'granted', 'revoked', 'expired')),
    consent_version TEXT NOT NULL DEFAULT '1.0',
    revocation_epoch INTEGER NOT NULL DEFAULT 0,
    expires_at TIMESTAMPTZ,
    source_authority TEXT NOT NULL DEFAULT 'main_vouch',
    updated_by TEXT NOT NULL DEFAULT 'system',
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (business_id, scope)
);

CREATE INDEX IF NOT EXISTS idx_ai_profile_rev_business ON ai_profile_revisions (business_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_ai_projects_business ON ai_project_estimates (business_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_ai_alerts_business_status ON ai_alerts (business_id, status, last_seen_at DESC);
CREATE INDEX IF NOT EXISTS idx_ai_jobs_business_status ON ai_jobs (business_id, status, updated_at DESC);

-- Tenant isolation via Row-Level Security (RLS)
-- Bind current_setting('app.current_business_id', true) per transaction.
ALTER TABLE ai_business_profiles ENABLE ROW LEVEL SECURITY;
ALTER TABLE ai_profile_revisions ENABLE ROW LEVEL SECURITY;
ALTER TABLE ai_project_estimates ENABLE ROW LEVEL SECURITY;
ALTER TABLE ai_usage_quotas ENABLE ROW LEVEL SECURITY;
ALTER TABLE ai_usage_events ENABLE ROW LEVEL SECURITY;
ALTER TABLE ai_alerts ENABLE ROW LEVEL SECURITY;
ALTER TABLE ai_jobs ENABLE ROW LEVEL SECURITY;

-- Example least-privilege policy template (review before applying):
-- CREATE POLICY tenant_isolation_profiles ON ai_business_profiles
--     USING (business_id = current_setting('app.current_business_id', true))
--     WITH CHECK (business_id = current_setting('app.current_business_id', true));
