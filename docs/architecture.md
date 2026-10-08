# Architecture

Mail RAG keeps Gmail as the source of truth and builds local files and database indexes for search and review.

## Data flow

1. The Gmail API lists messages and returns raw RFC 822 content.
2. Mail RAG writes unchanged message bytes to a local Maildir archive.
3. The MIME parser extracts searchable text and metadata. It removes NUL characters from parsed text values because PostgreSQL text fields cannot store them.
4. PostgreSQL stores message metadata, extracted text, sender records, action previews, and text chunks.
5. llama.cpp creates local Nomic embeddings for those chunks. Search combines PostgreSQL full-text results and vector results when vectors are available.
6. The optional answer mode sends a question and selected excerpts to the signed-in local Codex app-server.

The raw archive is independent of PostgreSQL. Back up both. A Gmail deletion is recorded locally as a tombstone; Mail RAG does not permanently delete Gmail messages.

## Optional IMAP access

Dovecot is optional. If enabled, its supplied configuration can expose the local Maildir over IMAP on `127.0.0.1:1993`. It does not fetch Gmail or update the Gmail API sync checkpoint. Mail RAG sync and search work without Dovecot.

## Local services

The web server binds to `127.0.0.1`. llama.cpp also binds to localhost by default. The `launchd/` and `systemd/` files are examples that require host-specific review before installation.
