"""Background embedding processor for document chunks.

Fetches chunks with status='new' or 'embedding_failed' from Firestore,
generates 384-dim Gemini embeddings in safe batches, updates Firestore vectors,
and keeps user_documents metadata status synchronized.
"""
import logging
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from typing import Optional
from firebase_admin import firestore
from google.cloud.firestore_v1.base_query import FieldFilter
from google.cloud.firestore_v1.vector import Vector
from services.embedder import EMBEDDING_MODEL, generate_embeddings_batch
from services.document_store import refresh_document_status, update_document_status

logger = logging.getLogger(__name__)

BATCH_SIZE = 50           # Safe batch size per Gemini embed_content request (max 100)
MAX_TOTAL_PER_RUN = 1000
MAX_PARALLEL_CALLS = 2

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
    """Embed unprocessed chunks in parallel batches without overlapping runs."""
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

        logger.info("[Scheduler] Starting Gemini embedding run (%s)...", EMBEDDING_MODEL)

        while total_seen < MAX_TOTAL_PER_RUN:
            pending = []
            window_limit = BATCH_SIZE * MAX_PARALLEL_CALLS

            for status in ("new", "embedding_failed"):
                docs = (
                    collection.where(filter=FieldFilter("status", "==", status))
                    .limit(window_limit)
                    .stream()
                )
                for doc in docs:
                    if doc.id not in seen_ids:
                        seen_ids.add(doc.id)
                        pending.append(doc)
                    if len(pending) >= window_limit:
                        break
                if len(pending) >= window_limit:
                    break

            if not pending:
                break

            total_seen += len(pending)
            sub_batches = [
                pending[i : i + BATCH_SIZE] for i in range(0, len(pending), BATCH_SIZE)
            ]

            with ThreadPoolExecutor(max_workers=MAX_PARALLEL_CALLS) as executor:
                futures = [
                    executor.submit(_embed_and_save_batch, batch, db)
                    for batch in sub_batches
                ]
                for future in as_completed(futures):
                    try:
                        s, f, affected = future.result()
                        total_success += s
                        total_fail += f
                        all_affected_docs.update(affected)
                    except Exception as exc:
                        logger.error("[Scheduler] Parallel batch crashed: %s", exc)
                        total_fail += BATCH_SIZE

            # Avoid spinning endlessly if all fetched chunks just failed again in this run
            if total_success == 0 and total_fail > 0:
                break

            if len(pending) < window_limit:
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

    for doc in query.stream():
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
