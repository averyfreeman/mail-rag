-- Gmail filter actions cannot mark incoming messages as Spam. Expire any
-- pending previews created by older Mail RAG builds before they can be run.
BEGIN;

UPDATE mail_rag.action_batches
SET status='expired', completed_at=now()
WHERE kind='filter-spam' AND status IN ('pending','processing');

ALTER TABLE mail_rag.action_batches
    DROP CONSTRAINT IF EXISTS action_batches_kind_check;
ALTER TABLE mail_rag.action_batches
    ADD CONSTRAINT action_batches_kind_check CHECK (
        kind IN ('trash','spam','not-spam','filter-trash','filter-never-spam','unsubscribe')
        OR (kind='filter-spam' AND status IN ('applied','failed','expired'))
    );

COMMIT;
