"""Request local Nomic embeddings from the configured llama.cpp server."""

from __future__ import annotations

import math
from typing import Any

import httpx

from .config import settings


def _request_embeddings(texts: list[str], prefix: str, timeout: float | None = None) -> list[list[float]]:
    if not texts:
        return []
    headers = {"Authorization": f"Bearer {settings.embedding_api_key}"} if settings.embedding_api_key else {}
    payload: dict[str, Any] = {
        "model": settings.embedding_model,
        "input": [prefix + text for text in texts],
        "encoding_format": "float",
    }
    try:
        response = httpx.post(settings.llama_embeddings_url, json=payload, headers=headers,
                              timeout=settings.embedding_timeout if timeout is None else timeout)
        response.raise_for_status()
        body = response.json()
    except httpx.HTTPStatusError as exc:
        response_body = exc.response.text.strip()
        if len(response_body) > 1200:
            response_body = response_body[:1200] + "…"
        detail = f"\nllama.cpp response body: {response_body}" if response_body else ""
        raise RuntimeError(
            f"Could not get embeddings from llama.cpp at {settings.llama_embeddings_url}: {exc}{detail}"
        ) from exc
    except (httpx.HTTPError, ValueError) as exc:
        raise RuntimeError(f"Could not get embeddings from llama.cpp at {settings.llama_embeddings_url}: {exc}") from exc
    data = body.get("data") if isinstance(body, dict) else None
    if not isinstance(data, list) or len(data) != len(texts):
        raise RuntimeError("llama.cpp returned an unexpected embeddings response.")
    ordered: list[list[float] | None] = [None] * len(texts)
    for fallback_index, item in enumerate(data):
        if not isinstance(item, dict) or not isinstance(item.get("embedding"), list):
            raise RuntimeError("llama.cpp returned an invalid embedding vector.")
        index = item.get("index", fallback_index)
        if not isinstance(index, int) or index < 0 or index >= len(texts) or ordered[index] is not None:
            raise RuntimeError("llama.cpp returned invalid embedding indexes.")
        vector: list[float] = []
        for value in item["embedding"]:
            if not isinstance(value, (int, float)) or not math.isfinite(value):
                raise RuntimeError("llama.cpp returned a non-finite embedding value.")
            vector.append(float(value))
        if len(vector) != settings.embedding_dimensions:
            raise RuntimeError(
                f"Embedding dimension mismatch: expected {settings.embedding_dimensions}, received {len(vector)}."
            )
        ordered[index] = vector
    if any(vector is None for vector in ordered):
        raise RuntimeError("llama.cpp omitted one or more requested embeddings.")
    return [vector for vector in ordered if vector is not None]


def embed_documents(texts: list[str]) -> list[list[float]]:
    """Embed message chunks with Nomic's document task prefix.

    Args:
        texts: Message chunks to embed.

    Returns:
        One embedding vector for each input, in input order.

    Raises:
        RuntimeError: If llama.cpp returns an error or invalid vectors.
    """
    return _request_embeddings(texts, "search_document: ")


def embed_query(text: str) -> list[float]:
    """Embed a search query with Nomic's query task prefix.

    Args:
        text: Search query text.

    Returns:
        The query embedding vector.

    Raises:
        RuntimeError: If llama.cpp returns an error or an invalid vector.
    """
    return _request_embeddings([text], "search_query: ", timeout=min(settings.embedding_timeout, 10.0))[0]


def vector_literal(vector: list[float]) -> str:
    """Format a vector as a pgvector input literal.

    Args:
        vector: Numeric embedding values.

    Returns:
        A bracketed comma-separated string accepted by pgvector.
    """
    return "[" + ",".join(format(value, ".8g") for value in vector) + "]"
