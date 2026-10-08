-- Remember Gmail minute-rate feedback so a restarted import does not repeat a known-too-fast rate.
BEGIN;

ALTER TABLE mail_rag.accounts
    ADD COLUMN IF NOT EXISTS gmail_quota_units_per_minute integer,
    ADD COLUMN IF NOT EXISTS gmail_quota_updated_at timestamptz;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'accounts_gmail_quota_units_per_minute_check'
          AND conrelid = 'mail_rag.accounts'::regclass
    ) THEN
        ALTER TABLE mail_rag.accounts
            ADD CONSTRAINT accounts_gmail_quota_units_per_minute_check
            CHECK (gmail_quota_units_per_minute IS NULL OR gmail_quota_units_per_minute > 0);
    END IF;
END
$$;

COMMIT;
