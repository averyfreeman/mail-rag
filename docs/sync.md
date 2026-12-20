# Gmail sync and quota pacing

`mail-rag sync` reads Gmail through the Gmail API. It imports message metadata and raw RFC 822 content into local storage without marking messages as read.

## Resumable initial import

Before listing messages, Mail RAG saves a Gmail history checkpoint. It stores each message and its indexed text in PostgreSQL, while writing the unchanged RFC 822 bytes to the local Maildir archive. If the process stops, the next run lists Gmail again, skips messages already stored, fetches the remainder, and replays changes since the saved checkpoint.

To inspect progress, run:

```sh
mail-rag status
mail-rag quota status
```

`mail-rag status` lists every imported account under `accounts`, with per-account
counts, sync state, and quota target. The top-level fields mirror the first account
for compatibility.

Authorize and sync additional accounts one at a time:

```sh
mail-rag authorize --write
mail-rag sync --account work@example.com
```

`--account` selects which authenticated account to sync; without it, `sync` uses the
first authenticated account. The initial import is complete when
`initial_sync_in_progress` is false, `last_full_sync` is set, and `sync_error` is null.
Follow the [recovery runbook](gmail-sync-recovery.md) after an import error. Do not
reset the checkpoint or quota ceiling as a routine retry step.

## Quota governor

Gmail charges quota units per API method. `messages.get` costs 20 units. Mail RAG spaces message fetches, retries transient failures, and lowers its saved target after Gmail reports a rate limit. After successful fetches, it raises a reduced target slowly up to the configured or manual ceiling. See Google's [Gmail API quota reference](https://developers.google.com/workspace/gmail/api/reference/quota) for current limits.

Inspect or set an account's persistent ceiling with:

```sh
mail-rag quota status
mail-rag quota set --units-per-minute 1800
```

The ceiling cannot exceed `MAIL_RAG_GMAIL_QUOTA_PER_MINUTE`. `mail-rag quota reset` removes both the manual ceiling and the learned rate, so the next sync starts at the configured limit. Use it only when you intend that change.

## Schedule syncs

The `launchd/` and `systemd/` directories contain optional service examples. Review and edit the relevant paths, user, group, environment file, and local service dependencies before installing an example. A scheduled sync still needs valid OAuth credentials and a reachable PostgreSQL database.
