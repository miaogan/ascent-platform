CREATE TABLE IF NOT EXISTS custom_agents (
    tenant_id      VARCHAR(64) NOT NULL,
    name           VARCHAR(64) NOT NULL,
    capabilities   JSONB NOT NULL DEFAULT '[]'::jsonb,
    kind           VARCHAR(16) NOT NULL DEFAULT 'http',
    endpoint       VARCHAR(512) NOT NULL DEFAULT '',
    timeout_ms     INTEGER NOT NULL DEFAULT 5000,
    priority       INTEGER NOT NULL DEFAULT 100,
    ttl_seconds    INTEGER NOT NULL DEFAULT 0,
    version        VARCHAR(32) NOT NULL DEFAULT '1.0',
    input_schema   JSONB NOT NULL DEFAULT '{}'::jsonb,
    output_schema  JSONB NOT NULL DEFAULT '{}'::jsonb,
    permissions    JSONB NOT NULL DEFAULT '[]'::jsonb,
    tenant_scope   VARCHAR(128) NOT NULL DEFAULT '',
    tools          JSONB NOT NULL DEFAULT '[]'::jsonb,
    skills         JSONB NOT NULL DEFAULT '[]'::jsonb,
    sandbox        JSONB NOT NULL DEFAULT '{}'::jsonb,
    prompt         TEXT NOT NULL DEFAULT '',
    kb_ids         JSONB NOT NULL DEFAULT '[]'::jsonb,
    model          VARCHAR(128) NOT NULL DEFAULT '',
    max_turns      INTEGER NOT NULL DEFAULT 0,
    token_budget   INTEGER NOT NULL DEFAULT 0,
    risk           VARCHAR(16) NOT NULL DEFAULT 'read',
    created_by     VARCHAR(64) NOT NULL DEFAULT '',
    created_at     TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at     TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (tenant_id, name)
);

ALTER TABLE custom_agents
    ADD COLUMN IF NOT EXISTS capabilities JSONB NOT NULL DEFAULT '[]'::jsonb,
    ADD COLUMN IF NOT EXISTS kind VARCHAR(16) NOT NULL DEFAULT 'http',
    ADD COLUMN IF NOT EXISTS endpoint VARCHAR(512) NOT NULL DEFAULT '',
    ADD COLUMN IF NOT EXISTS timeout_ms INTEGER NOT NULL DEFAULT 5000,
    ADD COLUMN IF NOT EXISTS priority INTEGER NOT NULL DEFAULT 100,
    ADD COLUMN IF NOT EXISTS ttl_seconds INTEGER NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS version VARCHAR(32) NOT NULL DEFAULT '1.0',
    ADD COLUMN IF NOT EXISTS input_schema JSONB NOT NULL DEFAULT '{}'::jsonb,
    ADD COLUMN IF NOT EXISTS output_schema JSONB NOT NULL DEFAULT '{}'::jsonb,
    ADD COLUMN IF NOT EXISTS permissions JSONB NOT NULL DEFAULT '[]'::jsonb,
    ADD COLUMN IF NOT EXISTS tenant_scope VARCHAR(128) NOT NULL DEFAULT '',
    ADD COLUMN IF NOT EXISTS tools JSONB NOT NULL DEFAULT '[]'::jsonb,
    ADD COLUMN IF NOT EXISTS skills JSONB NOT NULL DEFAULT '[]'::jsonb,
    ADD COLUMN IF NOT EXISTS sandbox JSONB NOT NULL DEFAULT '{}'::jsonb,
    ADD COLUMN IF NOT EXISTS prompt TEXT NOT NULL DEFAULT '',
    ADD COLUMN IF NOT EXISTS kb_ids JSONB NOT NULL DEFAULT '[]'::jsonb,
    ADD COLUMN IF NOT EXISTS model VARCHAR(128) NOT NULL DEFAULT '',
    ADD COLUMN IF NOT EXISTS max_turns INTEGER NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS token_budget INTEGER NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS risk VARCHAR(16) NOT NULL DEFAULT 'read',
    ADD COLUMN IF NOT EXISTS created_by VARCHAR(64) NOT NULL DEFAULT '',
    ADD COLUMN IF NOT EXISTS created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    ADD COLUMN IF NOT EXISTS updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW();

CREATE INDEX IF NOT EXISTS custom_agents_tenant_idx
    ON custom_agents (tenant_id, updated_at DESC);
CREATE INDEX IF NOT EXISTS custom_agents_expiry_idx
    ON custom_agents (updated_at)
    WHERE ttl_seconds > 0;

CREATE TABLE IF NOT EXISTS agent_approvals (
    id          VARCHAR(64) PRIMARY KEY,
    tenant_id   VARCHAR(64) NOT NULL,
    tool        VARCHAR(128) NOT NULL,
    args        JSONB NOT NULL DEFAULT '{}'::jsonb,
    risk        VARCHAR(16) NOT NULL DEFAULT 'read',
    user_id     VARCHAR(64) NOT NULL DEFAULT '',
    trace_id    VARCHAR(64) NOT NULL DEFAULT '',
    status      VARCHAR(16) NOT NULL DEFAULT 'pending',
    reason      TEXT NOT NULL DEFAULT '',
    decided_by  VARCHAR(64) NOT NULL DEFAULT '',
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    decided_at  TIMESTAMPTZ,
    expires_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS agent_approvals_pending_idx
    ON agent_approvals (tenant_id, status, created_at DESC);
CREATE INDEX IF NOT EXISTS agent_approvals_expiry_idx
    ON agent_approvals (expires_at);

CREATE TABLE IF NOT EXISTS audit_logs (
    id               VARCHAR(64) NOT NULL,
    tenant_id        VARCHAR(64) NOT NULL,
    user_id          VARCHAR(64) NOT NULL,
    action           VARCHAR(64) NOT NULL,
    resource_type    VARCHAR(32) NOT NULL,
    resource_id      VARCHAR(64) DEFAULT '',
    client_ip        VARCHAR(64) DEFAULT '',
    trace_id         VARCHAR(64) DEFAULT '',
    pii_masked_count INT DEFAULT 0,
    status_code      INT NOT NULL,
    metadata         JSONB DEFAULT '{}'::jsonb,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (id, created_at)
) PARTITION BY RANGE (created_at);

CREATE INDEX IF NOT EXISTS idx_audit_logs_tenant_time
    ON audit_logs (tenant_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_audit_logs_action
    ON audit_logs (tenant_id, action);

CREATE TABLE IF NOT EXISTS mcp_sessions (
    session_id       VARCHAR(64) PRIMARY KEY,
    tenant_id        VARCHAR(64) NOT NULL DEFAULT '',
    subscriptions    JSONB NOT NULL DEFAULT '{}'::jsonb,
    list_fingerprint VARCHAR(64) NOT NULL DEFAULT '',
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_mcp_sessions_updated
    ON mcp_sessions (updated_at);
