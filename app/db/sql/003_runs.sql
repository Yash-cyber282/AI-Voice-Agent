-- 003_runs.sql
-- Operational table for the API: one row per graph run. The graph's own state
-- lives in the LangGraph checkpoint tables created by PostgresSaver.setup();
-- this table only tracks which run is active (so a second POST /api/runs is
-- refused with 409) and lets the UI list recent runs after a restart.

CREATE TABLE IF NOT EXISTS runs (
    run_id      TEXT PRIMARY KEY,
    visit_date  DATE NOT NULL,
    status      TEXT NOT NULL
                CHECK (status IN ('awaiting_input', 'awaiting_review', 'completed', 'failed')),
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- At most one active run at a time, enforced by the database as well.
CREATE UNIQUE INDEX IF NOT EXISTS uq_runs_single_active
    ON runs ((TRUE))
    WHERE status IN ('awaiting_input', 'awaiting_review');

CREATE INDEX IF NOT EXISTS idx_runs_created_at ON runs (created_at DESC);
