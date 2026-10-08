-- Give the CLI a persistent, per-account quota ceiling for Gmail message.get calls.
BEGIN;

ALTER TABLE mail_rag.accounts
    ADD COLUMN IF NOT EXISTS gmail_quota_max_units_per_minute integer;

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'accounts_gmail_quota_max_units_per_minute_check'
          AND conrelid = 'mail_rag.accounts'::regclass
    ) THEN
        ALTER TABLE mail_rag.accounts
            ADD CONSTRAINT accounts_gmail_quota_max_units_per_minute_check
            CHECK (gmail_quota_max_units_per_minute IS NULL OR gmail_quota_max_units_per_minute > 0);
    END IF;
END
$$;

COMMIT;
