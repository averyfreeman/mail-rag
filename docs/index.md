# Mail RAG documentation

Mail RAG builds a searchable local archive of Gmail and provides a review-first interface for cleanup. Gmail remains the source of truth. The app stores original messages in a local Maildir and searchable data in PostgreSQL.

Dovecot is optional. When configured, it can serve the Maildir over IMAP. Gmail API handles sync, and PostgreSQL handles search and embeddings.

## Choose a guide

<div class="grid cards" markdown>

-   **Get started**

    Set up PostgreSQL, Gmail OAuth, the first sync, and the local review UI.

    [Open setup guide](setup.md)

-   **Sync and recover**

    Understand quota pacing and resume a partial import safely.

    [Open sync guide](sync.md) · [Open recovery runbook](gmail-sync-recovery.md)

-   **Search and review**

    Search messages, review senders, and approve Gmail cleanup actions.

    [Open search guide](search-and-triage.md)

-   **Embeddings**

    Run local llama.cpp embeddings and troubleshoot input-size errors.

    [Open embeddings guide](embeddings.md)

-   **Architecture**

    See how Gmail, Maildir, PostgreSQL, llama.cpp, and Codex fit together.

    [Open architecture](architecture.md)

-   **Terminal demo**

    Watch a synthetic import hit a quota limit and resume.

    [Open demo](demos.md)

</div>

The generated [Python reference](reference.md) documents public modules and callables. [Documentation development](contributing.md) covers local builds and the demo fixture.
