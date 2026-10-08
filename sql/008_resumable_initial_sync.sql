-- Preserve the original Gmail history baseline while a first full import spans runs.
BEGIN;

ALTER TABLE mail_rag.accounts
    ADD COLUMN IF NOT EXISTS gmail_full_sync_baseline_history_id bigint;

COMMIT;
