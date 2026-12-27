# Mail RAG

Mail RAG imports Gmail into a local archive so you can search and review messages before cleanup. Gmail remains the source of truth. PostgreSQL stores searchable text and embeddings; original RFC 822 messages stay in a local Maildir archive.

Gmail API is the sync backend. Dovecot is optional: when configured, it can serve the local Maildir archive over IMAP. Mail RAG does not need Dovecot to sync or search messages.

## Start here

Read the [setup guide](docs/setup.md) before connecting a Gmail account. It covers PostgreSQL, OAuth, the first sync, and the local review interface.

For a partial or failed import, follow the [Gmail sync recovery runbook](docs/gmail-sync-recovery.md). To understand the storage and model flow, see [architecture](docs/architecture.md).

## Commands

After setup, these commands import messages, show local status, and start the review interface:

```sh
mail-rag sync
mail-rag status
mail-rag serve
```

`mail-rag authorize` requests read-only Gmail access. `mail-rag authorize --write` requests the additional scopes used by approved cleanup actions. Gmail changes require a saved preview and a separate approval.

Semantic search and generated answers use optional local services. Start llama.cpp with `scripts/launch-llama-embeddings.sh`, then run `mail-rag embed`. The review interface can still use PostgreSQL full-text search when the embedding service is unavailable.

## Documentation and development

The [documentation source](docs/index.md) includes setup, sync recovery, embeddings, search, architecture, and Python API reference. The site is built with Astro Starlight from `docs-site/`. Build and preview it with:

```sh
cd docs-site
npm install
npm run dev
```

Run the existing tests and build the site with:

```sh
mail-rag/.venv/bin/python -m pytest
cd docs-site && npm run build
```

The terminal demo uses synthetic messages and does not connect to Gmail or PostgreSQL. See [the demo guide](docs/demos.md).
