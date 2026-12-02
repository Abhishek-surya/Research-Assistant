"""Background embedding processor for document chunks.

Fetches chunks with status='new' or 'embedding_failed' from Firestore,
generates 384-dim Gemini embeddings with Free-Tier-friendly pacing,
updates Firestore vectors in batches, and synchronizes user_documents metadata.
"""
import logging
import os
import threading
import time
from datetime import datetime, timezone
from typing import Optional
from firebase_admin import firestore
from google.cloud.firestore_v1.base_query import FieldFilter
from google.cloud.firestore_v1.vector import Vector
from services.embedder import EMBEDDING_MODEL, generate_embeddings_batch
from services.document_store import refresh_document_status, update_document_status

logger = logging.getLogger(__name__)

BATCH_SIZE = 40
MAX_TOTAL_PER_RUN = 1000
# Gemini Free Tier allows 100 embed items/min; pace large runs to stay safely below quota.
FREE_TIER_ITEMS_PER_WINDOW = int(os.environ.get("EMBED_RPM_BUDGET", "80"))

_scheduler_lock = threading.Lock()


def _embed_and_save_batch(batch_docs: list, db) -> tuple[int, int, set[tuple[str, str]]]:
    """Embed one batch of chunks and persist results using Firestore batch writes."""
    texts: list[str] = []
    valid_docs: list = []
    affected_docs: set[tuple[str, str]] = set()

    for doc in batch_docs:
        data = doc.to_dict()
        user_email = data.get("user_email", "")
        filename = data.get("filename") or data.get("document_name") or ""
        if user_email and filename:
            affected_docs.add((user_email, filename))

        text = data.get("text", "")
        if text.strip():
            texts.append(text)
            valid_docs.append(doc)
        else:
            try:
                doc.reference.update({"status": "skipped", "error": "Empty text"})
            except Exception:
                pass

    if not texts:
        return 0, 0, affected_docs

    success = 0
    fail = 0

    try:
        embeddings = generate_embeddings_batch(texts, task_type="RETRIEVAL_DOCUMENT")
        if len(embeddings) != len(valid_docs):
            raise ValueError(
                f"Embedding count mismatch: got {len(embeddings)} for {len(valid_docs)} chunks"
            )

        now = datetime.now(timezone.utc)
        write_batch = db.batch()
        for doc, embedding in zip(valid_docs, embeddings):
            write_batch.update(
                doc.reference,
                {
                    "embedding": Vector(embedding),
                    "embedding_model": EMBEDDING_MODEL,
                    "status": "processed",
                    "embedded_at": now,
                    "error": firestore.DELETE_FIELD,
                },
            )
        write_batch.commit()
        success += len(valid_docs)

    except Exception as exc:
        err_str = str(exc)[:500]
        logger.warning("[Scheduler] Batch embedding API call failed: %s", err_str)
        write_batch = db.batch()
        for doc in valid_docs:
            write_batch.update(
                doc.reference,
                {
                    "status": "embedding_failed",
                    "error": err_str,
                },
            )
        try:
            write_batch.commit()
        except Exception as batch_err:
            logger.error("[Scheduler] Failed to mark chunks as failed: %s", batch_err)
        fail += len(valid_docs)

    return success, fail, affected_docs


def process_pending_chunks() -> dict:
    """Embed unprocessed chunks sequentially with quota-aware pacing."""
    if not _scheduler_lock.acquire(blocking=False):
        logger.info("[Scheduler] Run already in progress; skipping duplicate trigger.")
        return {"processed": 0, "success": 0, "failed": 0, "skipped": True}

    try:
        db = firestore.client()
        collection = db.collection("document_chunks")

        total_success = 0
        total_fail = 0
        total_seen = 0
        seen_ids: set[str] = set()
        all_affected_docs: set[tuple[str, str]] = set()
        window_items = 0
        window_start = time.monotonic()

        logger.info("[Scheduler] Starting Gemini embedding run (%s)...", EMBEDDING_MODEL)

        while total_seen < MAX_TOTAL_PER_RUN:
            pending = []
            for status in ("new", "embedding_failed"):
                docs = (
                    collection.where(filter=FieldFilter("status", "==", status))
                    .limit(BATCH_SIZE)
                    .stream()
                )
                for doc in docs:
                    if doc.id not in seen_ids:
                        seen_ids.add(doc.id)
                        pending.append(doc)
                    if len(pending) >= BATCH_SIZE:
                        break
                if len(pending) >= BATCH_SIZE:
                    break

            if not pending:
                break

            # Pace requests if this run approaches the per-minute Free Tier item budget
            if window_items + len(pending) > FREE_TIER_ITEMS_PER_WINDOW and window_items > 0:
                elapsed = time.monotonic() - window_start
                if elapsed < 62.0:
                    sleep_s = 62.0 - elapsed
                    logger.info(
                        "[Scheduler] Pacing %.1fs to stay within Gemini Free Tier embedding quota...",
                        sleep_s,
                    )
                    time.sleep(sleep_s)
                window_items = 0
                window_start = time.monotonic()

            total_seen += len(pending)
            s, f, affected = _embed_and_save_batch(pending, db)
            total_success += s
            total_fail += f
            window_items += len(pending)
            all_affected_docs.update(affected)

            # Stop early if an entire batch fails even after embedder retries
            if s == 0 and f > 0:
                break

        for user_email, filename in all_affected_docs:
            try:
                refresh_document_status(user_email, filename, EMBEDDING_MODEL)
            except Exception as exc:
                logger.warning(
                    "[Scheduler] Could not refresh doc status for %s/%s: %s",
                    user_email,
                    filename,
                    exc,
                )

        logger.info(
            "[Scheduler] Finished run. seen=%d success=%d failed=%d",
            total_seen,
            total_success,
            total_fail,
        )
        return {
            "processed": total_seen,
            "success": total_success,
            "failed": total_fail,
        }
    finally:
        _scheduler_lock.release()


def requeue_user_chunks(
    user_email: str,
    filename: Optional[str] = None,
    include_outdated_models: bool = False,
) -> int:
    """Reset failed (or legacy non-Gemini) chunks for a user back to status='new'."""
    db = firestore.client()
    query = db.collection("document_chunks").where(
        filter=FieldFilter("user_email", "==", user_email)
    )
    if filename:
        query = query.where(filter=FieldFilter("filename", "==", filename))

    to_reset = []
    affected_files: set[str] = set()

    for doc in query.select(["status", "embedding_model", "filename", "document_name"]).stream():
        data = doc.to_dict()
        status = data.get("status", "new")
        model = data.get("embedding_model")
        needs_reset = status == "embedding_failed" or (
            include_outdated_models and model != EMBEDDING_MODEL
        )
        if needs_reset:
            to_reset.append(doc)
            fn = data.get("filename") or data.get("document_name")
            if fn:
                affected_files.add(fn)

    if not to_reset:
        return 0

    batch = db.batch()
    for idx, doc in enumerate(to_reset, 1):
        batch.update(
            doc.reference,
            {
                "status": "new",
                "error": firestore.DELETE_FIELD,
            },
        )
        if idx % 400 == 0:
            batch.commit()
            batch = db.batch()
    if len(to_reset) % 400 != 0:
        batch.commit()

    for fn in affected_files:
        update_document_status(user_email, fn, status="processing", error=None)

    return len(to_reset)
