-- Add safe restoration and future Never-spam filter actions.
BEGIN;

ALTER TABLE mail_rag.action_batches
    DROP CONSTRAINT IF EXISTS action_batches_kind_check;
ALTER TABLE mail_rag.action_batches
    ADD CONSTRAINT action_batches_kind_check CHECK (
        kind IN ('trash','spam','not-spam','filter-trash','filter-never-spam','unsubscribe')
        OR (kind='filter-spam' AND status IN ('applied','failed','expired'))
    );

COMMIT;
