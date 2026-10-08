# Gmail sync recovery

Use this runbook after an interrupted initial import or a sync error. The importer resumes from saved state and skips messages already stored.

## Check the current state

Make sure another sync is not running, then inspect the local status and quota target:

```sh
mail-rag status
mail-rag quota status
```

Read `sync_error` before changing settings. Gmail rate-limit responses and local parse or database errors need different fixes. The sync already spaces `messages.get` calls, retries transient responses, and saves quota feedback.

## Resume a partial import

After fixing the reported error, run:

```sh
mail-rag sync
```

The importer relists Gmail, skips IDs already stored, fetches the remaining messages, then replays history from the saved initial checkpoint. It records messages deleted from Gmail as local tombstones. Keep the checkpoint and saved quota ceiling; overlapping syncs are blocked by a PostgreSQL advisory lock.

For PostgreSQL `DataError` about NUL bytes, parsed email text must have NUL characters removed before it enters any PostgreSQL text field. Mail RAG does this at the MIME parser boundary. Keep the original RFC 822 bytes and hash unchanged in the Maildir archive. After a parser fix, retry `mail-rag sync`; do not delete the partially imported messages.

## Confirm completion and embed

The initial import is complete when `initial_sync_in_progress` is false, `last_full_sync` is set, and `sync_error` is empty. Then start llama.cpp if needed, run `mail-rag embed`, and check `mail-rag status` until `pending_embeddings` is zero.

Embedding commits each successful batch. If the command stops, fix the server error and run it again. See [local embeddings](embeddings.md) for physical batch size and request batch size settings.
