"""Embedding service powered by Google Gemini Embeddings API.

Uses gemini-embedding-001 with Matryoshka truncation to 384 dimensions so it
matches the existing Firestore vector index while keeping local RAM at 0 MB.
"""
import logging
import math
import os
import re
import time
from google.genai import types
from services.gemini_client import get_gemini_client

logger = logging.getLogger(__name__)

EMBEDDING_MODEL = os.environ.get("GEMINI_EMBEDDING_MODEL", "gemini-embedding-001")
EMBEDDING_DIMENSIONS = 384
MAX_RETRIES = 4


def _l2_normalize(vector: list[float]) -> list[float]:
    """Normalize truncated Matryoshka vectors for accurate cosine similarity."""
    norm = math.sqrt(sum(v * v for v in vector))
    if norm == 0.0:
        return vector
    return [float(v / norm) for v in vector]


def _is_retryable_error(err: Exception) -> bool:
    msg = str(err).lower()
    err_type = type(err).__name__.lower()
    non_retryable = (
        "400",
        "401",
        "403",
        "404",
        "api_key",
        "permission_denied",
        "invalid_argument",
        "perday",
        "per day",
    )
    if any(token in msg for token in non_retryable):
        return False

    retryable_tokens = (
        "429",
        "500",
        "502",
        "503",
        "504",
        "resource_exhausted",
        "unavailable",
        "timeout",
        "deadline",
        "connection reset",
        "connection aborted",
        "broken pipe",
        "eof",
        "readerror",
        "connecterror",
        "remoteprotocolerror",
    )
    return any(token in msg or token in err_type for token in retryable_tokens)


def _retry_delay_seconds(err: Exception, attempt: int) -> float:
    msg = str(err)
    lower = msg.lower()
    if "429" in msg or "resource_exhausted" in lower:
        # Respect server-suggested retryDelay / "Please retry in Xs"
        match = re.search(r"retry in (\d+(?:\.\d+)?)s", lower) or re.search(
            r"retrydelay[\"':\s]+(\d+)s", lower
        )
        if match:
            return min(max(float(match.group(1)) + 2.0, 10.0), 65.0)
        return 61.0 if "minute" in lower or "free_tier" in lower else min(2 ** (attempt + 2), 30.0)
    return float(min(2 ** (attempt + 1), 16))


def _embed_with_retry(contents: str | list[str], task_type: str) -> list[list[float]]:
    client = get_gemini_client()
    config = types.EmbedContentConfig(
        output_dimensionality=EMBEDDING_DIMENSIONS,
        task_type=task_type,
    )

    last_error: Exception | None = None
    for attempt in range(MAX_RETRIES):
        try:
            response = client.models.embed_content(
                model=EMBEDDING_MODEL,
                contents=contents,
                config=config,
            )
            if not response.embeddings:
                raise ValueError("Gemini API returned empty embeddings list.")
            return [_l2_normalize(list(item.values)) for item in response.embeddings]
        except Exception as exc:
            last_error = exc
            if not _is_retryable_error(exc) or attempt == MAX_RETRIES - 1:
                logger.error("[EMBEDDER] Embedding failed (%s): %s", type(exc).__name__, exc)
                raise
            delay = _retry_delay_seconds(exc, attempt)
            logger.warning(
                "[EMBEDDER] Transient error (%s, attempt %d/%d), retrying in %.1fs: %s",
                type(exc).__name__,
                attempt + 1,
                MAX_RETRIES,
                delay,
                str(exc)[:180],
            )
            time.sleep(delay)

    raise RuntimeError(f"Embedding failed after retries: {last_error}")


def generate_embedding(text: str, task_type: str = "RETRIEVAL_QUERY") -> list[float]:
    """Generate a normalized 384-dimensional vector embedding for a single text."""
    cleaned = (text or "").strip()
    if not cleaned:
        return []

    vectors = _embed_with_retry(cleaned, task_type=task_type)
    return vectors[0] if vectors else []


def generate_embeddings_batch(
    texts: list[str], task_type: str = "RETRIEVAL_DOCUMENT"
) -> list[list[float]]:
    """Generate normalized 384-dimensional vector embeddings for a batch of texts."""
    if not texts:
        return []

    sanitized = [t.strip() if t and t.strip() else " " for t in texts]
    return _embed_with_retry(sanitized, task_type=task_type)
