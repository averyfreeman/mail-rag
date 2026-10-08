#!/bin/sh
set -eu

SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
PROJECT_DIR=$(CDPATH= cd -- "$SCRIPT_DIR/.." && pwd)
DATA_DIR=${MAIL_RAG_DATA_DIR:-"$HOME/Library/Application Support/mail-rag"}
APP_ENV=${MAIL_RAG_APP_ENV:-"$DATA_DIR/secrets/app.env"}

if [ -f "$APP_ENV" ]; then
    set -a
    . "$APP_ENV"
    set +a
fi

exec "$PROJECT_DIR/.venv/bin/mail-rag" serve
