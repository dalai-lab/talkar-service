-- Migration v10: Platform-Wide $1.00 Upstream Safety Shutdown & Maintenance Mode
CREATE TABLE IF NOT EXISTS platform_safety_state (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    is_shutdown BOOLEAN NOT NULL DEFAULT FALSE,
    mode VARCHAR(32) NOT NULL DEFAULT 'normal',
    floor_usd NUMERIC(10, 4) NOT NULL DEFAULT 1.0000,
    triggered_by_vendor VARCHAR(32) NULL,
    triggered_balance_usd NUMERIC(12, 4) NULL,
    breached_vendors JSONB NOT NULL DEFAULT '[]'::jsonb,
    reason TEXT NULL,
    auto_pause_campaigns BOOLEAN NOT NULL DEFAULT TRUE,
    block_new_calls BOOLEAN NOT NULL DEFAULT TRUE,
    test_override_vendor VARCHAR(32) NULL,
    test_override_balance_usd NUMERIC(12, 4) NULL,
    test_override_expires_at TIMESTAMPTZ NULL,
    triggered_at TIMESTAMPTZ NULL,
    triggered_by_admin VARCHAR(255) NULL,
    cleared_at TIMESTAMPTZ NULL,
    cleared_by_admin VARCHAR(255) NULL,
    paused_campaign_ids JSONB NOT NULL DEFAULT '[]'::jsonb,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

INSERT INTO platform_safety_state (id) VALUES (1) ON CONFLICT (id) DO NOTHING;

CREATE TABLE IF NOT EXISTS platform_safety_events (
    id BIGSERIAL PRIMARY KEY,
    event_type VARCHAR(64) NOT NULL,
    mode VARCHAR(32) NOT NULL,
    triggered_by_vendor VARCHAR(32) NULL,
    simulated_balance_usd NUMERIC(12, 4) NULL,
    actor_email VARCHAR(255) NULL,
    affected_campaign_ids JSONB NOT NULL DEFAULT '[]'::jsonb,
    details JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_platform_safety_events_created_at
    ON platform_safety_events (created_at DESC);
