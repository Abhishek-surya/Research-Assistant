"""Document inventory, sync, retry, and deletion endpoints."""
import logging
import os
import time
from urllib.parse import unquote

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from fastapi.concurrency import run_in_threadpool
from firebase_admin import firestore
from google.cloud.firestore_v1.base_query import FieldFilter

from api.deps import verify_token
from services.document_store import (
    delete_document_meta,
    list_user_documents,
    update_document_status,
)
from services.embedding_scheduler import process_pending_chunks, requeue_user_chunks

logger = logging.getLogger(__name__)
router = APIRouter()

DATA_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "data"
)

_documents_cache: dict[str, dict] = {}
CACHE_TTL = 10  # seconds


def invalidate_user_doc_cache(user_email: str) -> None:
    _documents_cache.pop(user_email, None)


def _safe_local_path(user_email: str, filename: str) -> str:
    safe_name = os.path.basename(filename)
    return os.path.join(DATA_DIR, user_email, safe_name)


@router.post("/documents/sync")
async def force_sync(
    background_tasks: BackgroundTasks, user_token: dict = Depends(verify_token)
):
    """Clear cache, re-queue failed or legacy chunks, and run background embeddings."""
    user_email = user_token.get("email")
    if not user_email:
        raise HTTPException(status_code=400, detail="User email not found in token")

    invalidate_user_doc_cache(user_email)
    reset_count = await run_in_threadpool(
        requeue_user_chunks, user_email, None, True
    )
    background_tasks.add_task(process_pending_chunks)

    return {
        "message": "Cache cleared and embedding sync triggered.",
        "requeued_chunks": reset_count,
    }


@router.post("/documents/{filename:path}/retry")
async def retry_document_embedding(
    filename: str,
    background_tasks: BackgroundTasks,
    user_token: dict = Depends(verify_token),
):
    """Retry embedding for a single document (e.g. after transient failure or migration)."""
    user_email = user_token.get("email")
    if not user_email:
        raise HTTPException(status_code=400, detail="User email not found in token")

    clean_filename = os.path.basename(unquote(filename))
    if not clean_filename:
        raise HTTPException(status_code=400, detail="Invalid filename")

    invalidate_user_doc_cache(user_email)
    reset_count = await run_in_threadpool(
        requeue_user_chunks, user_email, clean_filename, True
    )
    await run_in_threadpool(
        update_document_status, user_email, clean_filename, "processing", None
    )
    background_tasks.add_task(process_pending_chunks)

    return {
        "message": f"Re-queued {reset_count} chunks for '{clean_filename}'.",
        "filename": clean_filename,
        "requeued_chunks": reset_count,
    }


@router.get("/documents")
async def list_documents(user_token: dict = Depends(verify_token)):
    user_email = user_token.get("email")
    if not user_email:
        raise HTTPException(status_code=400, detail="User email not found in token")

    now = time.time()
    cached = _documents_cache.get(user_email)
    if cached and (now - cached["time"] < CACHE_TTL):
        return {"documents": cached["documents"]}

    documents = await run_in_threadpool(list_user_documents, user_email)
    _documents_cache[user_email] = {"time": now, "documents": documents}
    return {"documents": documents}


def _delete_document_sync(user_email: str, filename: str) -> int:
    filepath = _safe_local_path(user_email, filename)
    if os.path.exists(filepath):
        os.remove(filepath)

    delete_document_meta(user_email, filename)

    db = firestore.client()
    chunks_ref = db.collection("document_chunks")
    deleted_count = 0
    batch = db.batch()
    seen_ids: set[str] = set()

    for field_name in ("filename", "document_name"):
        docs = (
            chunks_ref.where(filter=FieldFilter("user_email", "==", user_email))
            .where(filter=FieldFilter(field_name, "==", filename))
            .stream()
        )
        for doc in docs:
            if doc.id in seen_ids:
                continue
            seen_ids.add(doc.id)
            batch.delete(doc.reference)
            deleted_count += 1
            if deleted_count % 400 == 0:
                batch.commit()
                batch = db.batch()

    if deleted_count % 400 != 0:
        batch.commit()

    return deleted_count


@router.delete("/documents/{filename:path}")
async def delete_document(filename: str, user_token: dict = Depends(verify_token)):
    user_email = user_token.get("email")
    if not user_email:
        raise HTTPException(status_code=400, detail="User email not found in token")

    clean_filename = os.path.basename(unquote(filename))
    if not clean_filename:
        raise HTTPException(status_code=400, detail="Invalid filename")

    invalidate_user_doc_cache(user_email)
    deleted_count = await run_in_threadpool(
        _delete_document_sync, user_email, clean_filename
    )

    return {
        "message": f"Document '{clean_filename}' and {deleted_count} chunks deleted successfully",
        "filename": clean_filename,
        "chunks_deleted": deleted_count,
    }
