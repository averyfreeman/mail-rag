-- Run as the PostgreSQL owner inside database mail_rag.
CREATE EXTENSION IF NOT EXISTS pg_trgm;
CREATE EXTENSION IF NOT EXISTS unaccent;

CREATE SCHEMA IF NOT EXISTS mail_rag AUTHORIZATION CURRENT_USER;
SET search_path = mail_rag, public;

CREATE TABLE IF NOT EXISTS accounts (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    email text NOT NULL UNIQUE,
    provider text NOT NULL DEFAULT 'gmail',
    gmail_history_id bigint,
    last_full_sync_at timestamptz,
    last_sync_at timestamptz,
    sync_error text,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS gmail_labels (
    account_id uuid NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    label_id text NOT NULL,
    name text NOT NULL,
    label_type text NOT NULL DEFAULT 'user',
    PRIMARY KEY (account_id, label_id)
);

CREATE TABLE IF NOT EXISTS messages (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    account_id uuid NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    gmail_id text NOT NULL,
    thread_id text,
    rfc822_message_id text,
    sender_name text,
    sender_email text,
    sender_domain text,
    subject text NOT NULL DEFAULT '',
    snippet text NOT NULL DEFAULT '',
    sent_at timestamptz,
    internal_date timestamptz,
    body_text text NOT NULL DEFAULT '',
    body_html text NOT NULL DEFAULT '',
    raw_path text NOT NULL,
    raw_sha256 text NOT NULL,
    raw_size bigint NOT NULL DEFAULT 0,
    label_ids text[] NOT NULL DEFAULT '{}',
    is_read boolean NOT NULL DEFAULT false,
    is_starred boolean NOT NULL DEFAULT false,
    is_important boolean NOT NULL DEFAULT false,
    in_inbox boolean NOT NULL DEFAULT false,
    is_spam boolean NOT NULL DEFAULT false,
    is_draft boolean NOT NULL DEFAULT false,
    is_trashed boolean NOT NULL DEFAULT false,
    is_deleted boolean NOT NULL DEFAULT false,
    search_tsv tsvector GENERATED ALWAYS AS (
        setweight(to_tsvector('simple', coalesce(subject, '')), 'A') ||
        setweight(to_tsvector('simple', coalesce(sender_email, '') || ' ' || coalesce(sender_domain, '')), 'B') ||
        setweight(to_tsvector('simple', coalesce(body_text, '')), 'D')
    ) STORED,
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE(account_id, gmail_id)
);

CREATE INDEX IF NOT EXISTS messages_search_gin ON messages USING gin(search_tsv);
CREATE INDEX IF NOT EXISTS messages_date_idx ON messages(account_id, sent_at DESC);
CREATE INDEX IF NOT EXISTS messages_sender_idx ON messages(account_id, lower(sender_email), sent_at DESC);
CREATE INDEX IF NOT EXISTS messages_domain_idx ON messages(account_id, sender_domain, sent_at DESC);
CREATE INDEX IF NOT EXISTS messages_subject_trgm_idx ON messages USING gin(subject gin_trgm_ops);
CREATE INDEX IF NOT EXISTS messages_unread_idx ON messages(account_id, sent_at DESC) WHERE NOT is_read AND NOT is_deleted;

CREATE TABLE IF NOT EXISTS message_labels (
    message_id uuid NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
    account_id uuid NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    label_id text NOT NULL,
    PRIMARY KEY(message_id, label_id),
    FOREIGN KEY(account_id, label_id) REFERENCES gmail_labels(account_id, label_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS message_labels_label_idx ON message_labels(account_id, label_id, message_id);

CREATE TABLE IF NOT EXISTS participants (
    message_id uuid NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
    role text NOT NULL CHECK (role IN ('from','to','cc','bcc','reply-to')),
    display_name text NOT NULL DEFAULT '',
    email text NOT NULL,
    email_normalized text GENERATED ALWAYS AS (lower(email)) STORED,
    PRIMARY KEY(message_id, role, email_normalized)
);
CREATE INDEX IF NOT EXISTS participants_email_idx ON participants(email_normalized);

CREATE TABLE IF NOT EXISTS attachments (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    message_id uuid NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
    filename text NOT NULL DEFAULT '',
    mime_type text NOT NULL DEFAULT 'application/octet-stream',
    byte_size bigint NOT NULL DEFAULT 0,
    sha256 text,
    content_id text,
    is_inline boolean NOT NULL DEFAULT false
);
CREATE INDEX IF NOT EXISTS attachments_message_idx ON attachments(message_id);

CREATE TABLE IF NOT EXISTS extracted_links (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    message_id uuid NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
    url text NOT NULL,
    anchor_text text NOT NULL DEFAULT '',
    link_kind text NOT NULL DEFAULT 'other'
);
CREATE INDEX IF NOT EXISTS extracted_links_message_idx ON extracted_links(message_id);

CREATE TABLE IF NOT EXISTS unsubscribe_options (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    message_id uuid NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
    list_id text,
    endpoint_type text NOT NULL CHECK (endpoint_type IN ('https-one-click','https-manual','mailto')),
    endpoint text NOT NULL,
    one_click boolean NOT NULL DEFAULT false,
    dkim_covers_one_click boolean NOT NULL DEFAULT false,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE(message_id, endpoint)
);
CREATE INDEX IF NOT EXISTS unsubscribe_group_idx ON unsubscribe_options(list_id, endpoint_type, endpoint);

CREATE TABLE IF NOT EXISTS message_chunks (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    message_id uuid NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
    chunk_no integer NOT NULL,
    chunk_text text NOT NULL,
    search_tsv tsvector GENERATED ALWAYS AS (to_tsvector('simple', coalesce(chunk_text, ''))) STORED,
    UNIQUE(message_id, chunk_no)
);
CREATE INDEX IF NOT EXISTS message_chunks_search_gin ON message_chunks USING gin(search_tsv);

CREATE TABLE IF NOT EXISTS sender_profiles (
    account_id uuid NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    sender_email text NOT NULL,
    sender_domain text,
    category text NOT NULL DEFAULT 'unreviewed',
    confidence real,
    rationale text NOT NULL DEFAULT '',
    classification_source text NOT NULL DEFAULT 'rule',
    reviewed boolean NOT NULL DEFAULT false,
    updated_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY(account_id, sender_email)
);

CREATE TABLE IF NOT EXISTS action_batches (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    account_id uuid NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    kind text NOT NULL CHECK (kind IN ('trash','spam','not-spam','filter-trash','filter-never-spam','unsubscribe')),
    criteria jsonb NOT NULL,
    status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','processing','applied','failed','expired')),
    item_count integer NOT NULL DEFAULT 0,
    preview jsonb NOT NULL DEFAULT '{}',
    result jsonb NOT NULL DEFAULT '{}',
    created_at timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz NOT NULL DEFAULT now() + interval '2 hours',
    approved_at timestamptz,
    completed_at timestamptz
);

CREATE TABLE IF NOT EXISTS action_batch_items (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    batch_id uuid NOT NULL REFERENCES action_batches(id) ON DELETE CASCADE,
    message_id uuid REFERENCES messages(id) ON DELETE CASCADE,
    unsubscribe_option_id bigint REFERENCES unsubscribe_options(id) ON DELETE CASCADE,
    sender_email text,
    endpoint text
);
CREATE INDEX IF NOT EXISTS action_batch_items_batch_idx ON action_batch_items(batch_id);
CREATE UNIQUE INDEX IF NOT EXISTS action_batch_message_unique ON action_batch_items(batch_id,message_id) WHERE message_id IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS action_batch_option_unique ON action_batch_items(batch_id,unsubscribe_option_id) WHERE unsubscribe_option_id IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS action_batch_sender_unique ON action_batch_items(batch_id,lower(sender_email)) WHERE sender_email IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS action_batch_endpoint_unique ON action_batch_items(batch_id,endpoint) WHERE endpoint IS NOT NULL;

CREATE TABLE IF NOT EXISTS action_audit (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    batch_id uuid REFERENCES action_batches(id) ON DELETE SET NULL,
    action text NOT NULL,
    detail jsonb NOT NULL DEFAULT '{}',
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS dovecot_users (
    username text PRIMARY KEY,
    password text NOT NULL,
    home text NOT NULL,
    uid integer NOT NULL,
    gid integer NOT NULL,
    active boolean NOT NULL DEFAULT true
);

CREATE OR REPLACE VIEW sender_overview AS
SELECT m.account_id, lower(m.sender_email) AS sender_email,
       max(m.sender_name) AS sender_name, max(m.sender_domain) AS sender_domain,
       count(DISTINCT m.id) AS message_count,
       count(DISTINCT m.id) FILTER (WHERE NOT m.is_read) AS unread_count,
       max(m.sent_at) AS latest_at,
       bool_or(u.message_id IS NOT NULL) AS has_unsubscribe,
       max(sp.category) AS category,
       max(sp.rationale) AS rationale
FROM messages m
LEFT JOIN unsubscribe_options u ON u.message_id = m.id
LEFT JOIN sender_profiles sp ON sp.account_id = m.account_id AND lower(sp.sender_email) = lower(m.sender_email)
WHERE m.sender_email IS NOT NULL AND NOT m.is_deleted
GROUP BY m.account_id, lower(m.sender_email);

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'dovecot') THEN
        GRANT USAGE ON SCHEMA mail_rag TO dovecot;
        GRANT SELECT ON mail_rag.dovecot_users TO dovecot;
    END IF;
END
$$;
