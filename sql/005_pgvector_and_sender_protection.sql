-- Restore local semantic search and add an explicit trusted-sender allowlist.
BEGIN;

CREATE EXTENSION IF NOT EXISTS vector;

ALTER TABLE mail_rag.message_chunks
    ADD COLUMN IF NOT EXISTS embedding vector(768),
    ADD COLUMN IF NOT EXISTS embedding_model text,
    ADD COLUMN IF NOT EXISTS embedded_at timestamptz;

CREATE INDEX IF NOT EXISTS message_chunks_embedding_hnsw
    ON mail_rag.message_chunks USING hnsw (embedding vector_cosine_ops)
    WHERE embedding IS NOT NULL;
CREATE INDEX IF NOT EXISTS message_chunks_pending_idx
    ON mail_rag.message_chunks(id)
    WHERE embedding IS NULL;

ALTER TABLE mail_rag.sender_profiles
    ADD COLUMN IF NOT EXISTS protected boolean NOT NULL DEFAULT false;
CREATE INDEX IF NOT EXISTS sender_profiles_protected_idx
    ON mail_rag.sender_profiles(account_id, lower(sender_email))
    WHERE protected;

CREATE OR REPLACE VIEW mail_rag.sender_overview AS
SELECT m.account_id, lower(m.sender_email) AS sender_email,
       max(m.sender_name) AS sender_name, max(m.sender_domain) AS sender_domain,
       count(DISTINCT m.id) AS message_count,
       count(DISTINCT m.id) FILTER (WHERE NOT m.is_read) AS unread_count,
       max(m.sent_at) AS latest_at,
       bool_or(u.message_id IS NOT NULL) AS has_unsubscribe,
       max(sp.category) AS category,
       max(sp.rationale) AS rationale,
       bool_or(coalesce(sp.protected, false)) AS protected
FROM mail_rag.messages m
LEFT JOIN mail_rag.unsubscribe_options u ON u.message_id = m.id
LEFT JOIN mail_rag.sender_profiles sp ON sp.account_id = m.account_id AND lower(sp.sender_email) = lower(m.sender_email)
WHERE m.sender_email IS NOT NULL AND NOT m.is_deleted
GROUP BY m.account_id, lower(m.sender_email);

COMMIT;
