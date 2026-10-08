# Local embeddings

Mail RAG sends document and query text to llama.cpp's OpenAI-compatible `/v1/embeddings` endpoint. The default endpoint is `http://127.0.0.1:8080/v1/embeddings`; the default model is Nomic Embed Text v1.5 Q8_0 with 768-dimensional vectors.

## Start the server and embed pending chunks

Start the server in one terminal:

```sh
scripts/launch-llama-embeddings.sh
```

When the server reports that it is listening, run the embedding job in another terminal:

```sh
mail-rag embed
```

Mail RAG saves vectors after each successful request. If the command stops, check `mail-rag status` and run `mail-rag embed` again. It processes chunks without a current vector for the configured model.

Use `--limit` for a smaller run and `--batch-size` to control the number of chunks in each HTTP request:

```sh
mail-rag embed --limit 1000 --batch-size 16
```

The request batch size controls how many chunks llama.cpp receives at once. It does not change the maximum token length of one chunk.

## Tune llama.cpp's physical batch

The launcher defaults `LLAMA_ARG_UBATCH` to 2,048 tokens. Override it when the machine has less memory or the model uses a smaller context:

```sh
LLAMA_ARG_UBATCH=1024 scripts/launch-llama-embeddings.sh
```

If llama.cpp returns an error such as `input (N tokens) is too large to process`, set `LLAMA_ARG_UBATCH` to at least the reported token count and restart the server. Lowering `mail-rag embed --batch-size` can reduce request memory and queue pressure, but cannot make one oversized input fit. Split the input if it exceeds the model context.

The server can return HTTP 500 for an input or batch the model cannot process. Mail RAG includes the response body in its error to help distinguish a server-side input limit from an application or network failure.
