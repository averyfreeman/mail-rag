-- Remove local embedding inference and index email chunks with PostgreSQL FTS.
-- The current archive has no imported messages or chunks; DROP EXTENSION uses
-- RESTRICT by default and will fail safely if anything else depends on vector.
BEGIN;

DROP INDEX IF EXISTS mail_rag.message_chunks_embedding_hnsw;
DROP INDEX IF EXISTS mail_rag.message_chunks_pending_idx;
ALTER TABLE mail_rag.message_chunks DROP COLUMN IF EXISTS embedding;
ALTER TABLE mail_rag.message_chunks DROP COLUMN IF EXISTS embedded_at;
ALTER TABLE mail_rag.message_chunks
    ADD COLUMN IF NOT EXISTS search_tsv tsvector
    GENERATED ALWAYS AS (to_tsvector('simple', coalesce(chunk_text, ''))) STORED;
CREATE INDEX IF NOT EXISTS message_chunks_search_gin
    ON mail_rag.message_chunks USING gin(search_tsv);

DROP INDEX IF EXISTS mail_rag.messages_search_gin;
ALTER TABLE mail_rag.messages DROP COLUMN IF EXISTS search_tsv;
ALTER TABLE mail_rag.messages
    ADD COLUMN search_tsv tsvector GENERATED ALWAYS AS (
        setweight(to_tsvector('simple', coalesce(subject, '')), 'A') ||
        setweight(to_tsvector('simple', coalesce(sender_email, '') || ' ' || coalesce(sender_domain, '')), 'B') ||
        setweight(to_tsvector('simple', coalesce(body_text, '')), 'D')
    ) STORED;
CREATE INDEX messages_search_gin ON mail_rag.messages USING gin(search_tsv);

DROP EXTENSION IF EXISTS vector;

COMMIT;
