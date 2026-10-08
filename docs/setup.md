# Set up Mail RAG

Mail RAG runs locally and uses Gmail's installed-app OAuth flow. Complete database setup before authorizing or syncing an account.

## Requirements

- Python 3.14 or later and [uv](https://docs.astral.sh/uv/).
- PostgreSQL 18 with the pgvector extension available.
- A Google Cloud OAuth client of type **Desktop app** with the Gmail API enabled.
- llama.cpp for semantic search and embeddings. It is optional for initial sync and PostgreSQL full-text search.
- Codex CLI for query expansion, answer generation, and sender suggestions.

## Install and prepare PostgreSQL

From the project directory, install the application and create a database:

```sh
uv sync
createdb mail_rag
```

Apply the ordered SQL migrations once to a fresh database:

```sh
for migration in sql/00*.sql; do
  psql -v ON_ERROR_STOP=1 -d mail_rag -f "$migration"
done
```

For an existing database, check which migrations have already been applied and run only the missing ones in numerical order. Do not rerun the full migration sequence over an initialized database.

On macOS, the default PostgreSQL connection uses the Homebrew socket at `/tmp` and your current macOS username. Set `MAIL_RAG_DSN` if your database uses another role, host, or socket. The sample file at `config/macos-app.env.example` contains a `REPLACE_WITH_POSTGRES_ROLE` placeholder; replace it before using that file.

## Configure local secrets

The default macOS data directory is `~/Library/Application Support/mail-rag`. Keep OAuth files and the UI token in its private `secrets` directory:

```sh
mkdir -p "$HOME/Library/Application Support/mail-rag/secrets"
chmod 700 "$HOME/Library/Application Support/mail-rag/secrets"
cp config/macos-app.env.example \
  "$HOME/Library/Application Support/mail-rag/secrets/app.env"
chmod 600 "$HOME/Library/Application Support/mail-rag/secrets/app.env"
```

Edit `app.env`: replace the PostgreSQL role placeholder and set `MAIL_RAG_UI_TOKEN` to a random value, such as the output of `openssl rand -hex 32`.

Copy the OAuth Desktop app JSON to:

```text
~/Library/Application Support/mail-rag/secrets/google-oauth.json
```

Restrict its permissions, then authorize read-only access:

```sh
chmod 600 "$HOME/Library/Application Support/mail-rag/secrets/google-oauth.json"
mail-rag authorize
```

The read-only flow requests `gmail.readonly`. `mail-rag authorize --write` also requests `gmail.modify` and `gmail.settings.basic` for reviewed message actions and filter management. Mail RAG does not request Gmail's permanent-delete scope.

If the OAuth consent screen remains in Testing, Google may expire refresh tokens after seven days for Gmail scopes. See [Google's OAuth testing-status rules](https://support.google.com/cloud/answer/15549945?hl=en).

## Import and open the review UI

Run the read-only import and inspect its status:

```sh
mail-rag sync
mail-rag status
mail-rag quota status
```

The first sync includes Inbox, sent mail, custom labels, Spam, Trash, and Drafts. It does not mark messages as read. The sync saves a Gmail history checkpoint and skips messages already stored when an initial import resumes. Read [sync and quota](sync.md) before changing a saved quota ceiling.

Load the app environment and start the local interface:

```sh
set -a
. "$HOME/Library/Application Support/mail-rag/secrets/app.env"
set +a
mail-rag serve
```

Open <http://127.0.0.1:8787>. The server binds to localhost and requires the UI token for approval actions.
