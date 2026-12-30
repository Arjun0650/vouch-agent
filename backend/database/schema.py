"""Additive SQLite schema for the dashboard and durable AI-13 state.

Only CREATE TABLE IF NOT EXISTS statements are used: the existing vendors,
bills and memories tables are never dropped, recreated or modified.
"""

import db

SCHEMA_VERSION = "1.2.0"

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS ai_schema_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS datasets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    original_filename TEXT NOT NULL,
    storage_path TEXT NOT NULL,
    file_size INTEGER NOT NULL DEFAULT 0,
    row_count INTEGER NOT NULL DEFAULT 0,
    column_count INTEGER NOT NULL DEFAULT 0,
    columns_json TEXT NOT NULL DEFAULT '[]',
    dtypes_json TEXT NOT NULL DEFAULT '{}',
    missing_json TEXT NOT NULL DEFAULT '{}',
    total_missing INTEGER NOT NULL DEFAULT 0,
    duplicate_rows INTEGER NOT NULL DEFAULT 0,
    completeness REAL NOT NULL DEFAULT 100.0,
    status TEXT NOT NULL DEFAULT 'ready',
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS conversations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    dataset_id INTEGER,
    dataset_name TEXT,
    title TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    FOREIGN KEY (dataset_id) REFERENCES datasets(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    conversation_id INTEGER NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
    content TEXT NOT NULL,
    supporting_json TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    FOREIGN KEY (conversation_id) REFERENCES conversations(id) ON DELETE CASCADE
);

-- AI-13 durable, tenant-scoped intelligence and operational tables
CREATE TABLE IF NOT EXISTS ai_business_profiles (
    business_id TEXT PRIMARY KEY,
    preferences_json TEXT NOT NULL DEFAULT '{}',
    facts_json TEXT NOT NULL DEFAULT '{}',
    cost_knowledge_json TEXT NOT NULL DEFAULT '{}',
    customer_intel_json TEXT NOT NULL DEFAULT '{}',
    consent_revoked INTEGER NOT NULL DEFAULT 0 CHECK (consent_revoked IN (0, 1)),
    consent_updated_at TEXT,
    last_confirmed_at TEXT,
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS ai_profile_revisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    business_id TEXT NOT NULL,
    section TEXT NOT NULL,
    field_key TEXT NOT NULL,
    old_value_json TEXT,
    new_value_json TEXT,
    source_type TEXT NOT NULL CHECK (source_type IN ('user_confirmed', 'system_verified', 'ai_suggested')),
    confirmed INTEGER NOT NULL DEFAULT 0 CHECK (confirmed IN (0, 1)),
    updated_by TEXT NOT NULL DEFAULT 'system',
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS ai_project_estimates (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    business_id TEXT NOT NULL,
    project_name TEXT NOT NULL,
    labour_minor INTEGER NOT NULL DEFAULT 0,
    materials_minor INTEGER NOT NULL DEFAULT 0,
    transportation_minor INTEGER NOT NULL DEFAULT 0,
    equipment_minor INTEGER NOT NULL DEFAULT 0,
    overhead_minor INTEGER NOT NULL DEFAULT 0,
    contingency_pct REAL NOT NULL DEFAULT 10.0,
    estimated_cost_minor INTEGER NOT NULL DEFAULT 0,
    quoted_price_minor INTEGER NOT NULL DEFAULT 0,
    actual_cost_minor INTEGER,
    currency TEXT NOT NULL DEFAULT 'INR',
    status TEXT NOT NULL DEFAULT 'planned',
    source_type TEXT NOT NULL DEFAULT 'user_confirmed',
    confirmed INTEGER NOT NULL DEFAULT 1 CHECK (confirmed IN (0, 1)),
    last_confirmed_at TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS ai_usage_quotas (
    business_id TEXT NOT NULL,
    portal TEXT NOT NULL DEFAULT 'business',
    usage_date TEXT NOT NULL,
    request_count INTEGER NOT NULL DEFAULT 0,
    daily_limit INTEGER NOT NULL DEFAULT 500,
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (business_id, portal, usage_date)
);

CREATE TABLE IF NOT EXISTS ai_usage_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    business_id TEXT NOT NULL,
    portal TEXT NOT NULL DEFAULT 'business',
    usage_date TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    model TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (business_id, idempotency_key)
);

CREATE TABLE IF NOT EXISTS ai_alerts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    business_id TEXT NOT NULL,
    dedup_key TEXT NOT NULL,
    severity TEXT NOT NULL,
    category TEXT NOT NULL,
    entity_ref TEXT NOT NULL DEFAULT '',
    message TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'acknowledged', 'resolved')),
    occurrences INTEGER NOT NULL DEFAULT 1,
    first_seen_at TEXT NOT NULL DEFAULT (datetime('now')),
    last_seen_at TEXT NOT NULL DEFAULT (datetime('now')),
    acknowledged_by TEXT,
    acknowledged_at TEXT,
    resolved_by TEXT,
    resolved_at TEXT,
    UNIQUE (business_id, dedup_key)
);

CREATE TABLE IF NOT EXISTS ai_jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    business_id TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    job_type TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'running', 'completed', 'failed', 'cancelled')),
    attempts INTEGER NOT NULL DEFAULT 0,
    max_retries INTEGER NOT NULL DEFAULT 2,
    owner_id TEXT,
    lease_expires_at TEXT,
    next_retry_at TEXT,
    consent_epoch INTEGER NOT NULL DEFAULT 0,
    cancelled_at TEXT,
    last_error TEXT,
    result_json TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (business_id, idempotency_key)
);

CREATE TABLE IF NOT EXISTS ai_consent_records (
    business_id TEXT NOT NULL,
    scope TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('unknown', 'granted', 'revoked', 'expired')),
    consent_version TEXT NOT NULL DEFAULT '1.0',
    revocation_epoch INTEGER NOT NULL DEFAULT 0,
    expires_at TEXT,
    source_authority TEXT NOT NULL DEFAULT 'local',
    updated_by TEXT NOT NULL DEFAULT 'system',
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (business_id, scope)
);

CREATE INDEX IF NOT EXISTS idx_messages_conversation ON messages(conversation_id);
CREATE INDEX IF NOT EXISTS idx_conversations_updated ON conversations(updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_datasets_created ON datasets(created_at DESC);
CREATE INDEX IF NOT EXISTS idx_ai_profile_rev_business ON ai_profile_revisions(business_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_ai_projects_business ON ai_project_estimates(business_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_ai_alerts_business_status ON ai_alerts(business_id, status, last_seen_at DESC);
CREATE INDEX IF NOT EXISTS idx_ai_jobs_business_status ON ai_jobs(business_id, status, updated_at DESC);
"""


def _ensure_column(conn, table: str, column: str, definition: str) -> None:
    cols = {row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    if column not in cols:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


def init_dashboard_schema() -> None:
    """Create dashboard and AI-13/AI-14 tables if needed. Safe to call on every startup."""
    with db.get_connection() as conn:
        conn.executescript(SCHEMA_SQL)
        _ensure_column(conn, "datasets", "business_id", "TEXT NOT NULL DEFAULT 'vouch-ai-business'")
        _ensure_column(conn, "conversations", "business_id", "TEXT NOT NULL DEFAULT 'vouch-ai-business'")
        # Additive AI-14 lease/epoch columns for existing SQLite ai_jobs tables
        _ensure_column(conn, "ai_jobs", "owner_id", "TEXT")
        _ensure_column(conn, "ai_jobs", "lease_expires_at", "TEXT")
        _ensure_column(conn, "ai_jobs", "next_retry_at", "TEXT")
        _ensure_column(conn, "ai_jobs", "consent_epoch", "INTEGER NOT NULL DEFAULT 0")
        _ensure_column(conn, "ai_jobs", "cancelled_at", "TEXT")
        conn.execute(
            """
            INSERT INTO ai_schema_meta (key, value, updated_at)
            VALUES ('schema_version', ?, datetime('now'))
            ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
            """,
            (SCHEMA_VERSION,),
        )
