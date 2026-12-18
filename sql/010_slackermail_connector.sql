BEGIN;

SET search_path = mail_rag, public;

CREATE TABLE IF NOT EXISTS slack_account_routes (
    account_id uuid PRIMARY KEY REFERENCES accounts(id) ON DELETE CASCADE,
    slack_channel_id text NOT NULL,
    enabled boolean NOT NULL DEFAULT true,
    deliver_after timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS slack_deliveries (
    channel_thread_id text PRIMARY KEY,
    channel_id text NOT NULL,
    account_id uuid NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    message_id uuid NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
    is_snooze_reminder boolean NOT NULL DEFAULT false,
    delivered_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS slack_deliveries_message_idx
    ON slack_deliveries(account_id, message_id);

CREATE TABLE IF NOT EXISTS slack_snoozes (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    account_id uuid NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    message_id uuid NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
    wake_at timestamptz NOT NULL,
    status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'sent', 'cancelled')),
    created_at timestamptz NOT NULL DEFAULT now(),
    sent_at timestamptz
);
CREATE INDEX IF NOT EXISTS slack_snoozes_due_idx
    ON slack_snoozes(wake_at) WHERE status = 'pending';

CREATE TABLE IF NOT EXISTS slack_triage_events (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    account_id uuid REFERENCES accounts(id) ON DELETE SET NULL,
    message_id uuid REFERENCES messages(id) ON DELETE SET NULL,
    channel_thread_id text NOT NULL,
    source text NOT NULL CHECK (source IN ('thread_reply', 'quick_button', 'dashboard')),
    command text NOT NULL,
    argument text,
    status text NOT NULL CHECK (status IN ('ok', 'ignored', 'blocked_protected', 'dry_run', 'error')),
    detail text NOT NULL DEFAULT '',
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS slack_triage_events_recent_idx
    ON slack_triage_events(created_at DESC);

CREATE TABLE IF NOT EXISTS slack_connector_heartbeat (
    connector_name text PRIMARY KEY DEFAULT 'slackermail',
    status text NOT NULL DEFAULT 'running',
    last_seen_at timestamptz NOT NULL DEFAULT now(),
    last_error text,
    delivered_total bigint NOT NULL DEFAULT 0
);

COMMIT;
