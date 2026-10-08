# Agent guidance

## Documentation

Use the [`$write-better` skill](https://github.com/plannotator/write-better/tree/main/skills/write-better) for documentation and public Python docstrings. Apply it to Markdown pages, README and agent guidance, examples, and demo transcripts. If the skill is unavailable, install it before editing prose.

Describe current behavior and preserve facts. Do not add personal mailbox data, credentials, local account names, or machine-specific state to public documentation.

Describe Dovecot as optional IMAP access to the local Maildir archive. Gmail API is the sync backend; Dovecot is not required for sync or search.

## Gmail sync

For a partial import or sync failure, follow the [Gmail sync recovery runbook](docs/gmail-sync-recovery.md). Preserve the saved quota ceiling and initial history checkpoint when resuming.
