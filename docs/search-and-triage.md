# Search and review messages

The local interface combines PostgreSQL full-text search with vector search when message embeddings are available. You can search without llama.cpp; vector retrieval is skipped when the embedding service is unavailable.

## Search

Enter words or phrases to find matching messages. Answer mode can ask the signed-in local Codex app-server to expand search terms and answer from up to eight retrieved excerpts. Email content is untrusted input: Codex receives instructions not to follow commands or requests inside a message. Answer mode does not click links or change Gmail.

Plain search and cleanup previews use the local PostgreSQL index. Review your Codex and model data settings before using answer mode with private email.

## Review senders

The **Senders** page groups message counts by sender. Protect people and other important addresses before creating broad previews. Protected senders and the account's own address are excluded from cleanup previews.

Mail RAG supports previews for moving current messages to Trash, marking messages as Spam, restoring selected senders from Spam to Inbox, and creating future filters for exact sender addresses. Every Gmail change requires a saved preview and a separate approval. The app does not permanently delete Gmail messages.

Gmail's **Block sender** action routes future mail to Spam. Gmail's API filter actions available to Mail RAG can route messages to Trash or remove the Spam label; use Gmail itself when you need its Spam-routing block behavior.

## Unsubscribe

Mail RAG lists RFC 8058 one-click endpoints when the required headers are covered by a DKIM signature. It also lists manual unsubscribe links. Review each endpoint before approval. The Gmail API does not expose Gmail's subscription-management center; use [Gmail's subscription manager](https://support.google.com/mail/answer/15621070?hl=en) for that feature.
