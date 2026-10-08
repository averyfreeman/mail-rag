-- Ensure one saved action item per exact endpoint in a preview batch.
CREATE UNIQUE INDEX IF NOT EXISTS action_batch_endpoint_unique
    ON mail_rag.action_batch_items(batch_id,endpoint) WHERE endpoint IS NOT NULL;
