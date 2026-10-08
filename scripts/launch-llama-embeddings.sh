#!/bin/sh
set -eu

LLAMA_SERVER=${MAIL_RAG_LLAMA_SERVER:-/opt/homebrew/bin/llama-server}
# Pooled embedding inputs must fit in one physical batch. Keep this overrideable
# for machines with less memory or a different model/context size.
: "${LLAMA_ARG_UBATCH:=2048}"
export LLAMA_ARG_UBATCH

exec "$LLAMA_SERVER" \
    --embedding \
    --pooling mean \
    -hf nomic-ai/nomic-embed-text-v1.5-GGUF:Q8_0 \
    --alias nomic-embed-text-v1.5 \
    --host 127.0.0.1 \
    --port 8080
