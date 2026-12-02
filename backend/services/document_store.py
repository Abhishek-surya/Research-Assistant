"""Firestore-backed metadata store for user documents.

Keeps document inventory, processing status, and error reasons persistent
across ephemeral container restarts (Render) as well as VPS deployments (Vultr).
"""
import hashlib
import logging
from datetime import datetime, timezone
from typing import Optional
from firebase_admin import firestore
from google.cloud.firestore_v1.base_query import FieldFilter

logger = logging.getLogger(__name__)

COLLECTION_NAME = "user_documents"


def doc_id_for(user_email: str, filename: str) -> str:
    """Deterministic Firestore document ID for a (user_email, filename) pair."""
    raw = f"{user_email.lower().strip()}::{filename}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def upsert_document(
    user_email: str,
    filename: str,
    name: str,
    doc_type: str,
    source_url: str = "",
    size: int = 0,
    char_count: int = 0,
    chunk_count: int = 0,
    status: str = "processing",
    error: Optional[str] = None,
    embedding_model: Optional[str] = None,
) -> None:
    """Create or overwrite a document metadata record in Firestore."""
    db = firestore.client()
    now = datetime.now(timezone.utc)
    doc_ref = db.collection(COLLECTION_NAME).document(doc_id_for(user_email, filename))

    payload = {
        "user_email": user_email,
        "filename": filename,
        "name": name or filename,
        "type": doc_type,
        "source_url": source_url,
        "size": size,
        "char_count": char_count,
        "chunk_count": chunk_count,
        "status": status,
        "error": error,
        "embedding_model": embedding_model,
        "created_at": now,
        "updated_at": now,
    }
    doc_ref.set(payload)


def update_document_status(
    user_email: str,
    filename: str,
    status: str,
    error: Optional[str] = None,
    embedding_model: Optional[str] = None,
) -> None:
    """Update status/error on an existing document metadata record (creates minimal if missing)."""
    db = firestore.client()
    now = datetime.now(timezone.utc)
    doc_ref = db.collection(COLLECTION_NAME).document(doc_id_for(user_email, filename))

    updates = {
        "status": status,
        "error": error,
        "updated_at": now,
    }
    if embedding_model is not None:
        updates["embedding_model"] = embedding_model

    try:
        doc_ref.update(updates)
    except Exception:
        # Document metadata might not exist for legacy chunks uploaded prior to this collection
        doc_ref.set(
            {
                "user_email": user_email,
                "filename": filename,
                "name": filename,
                "type": "web" if filename.endswith(".html") else ("pdf" if filename.endswith(".pdf") else "text"),
                "source_url": "",
                "size": 0,
                "char_count": 0,
                "chunk_count": 0,
                "created_at": now,
                **updates,
            },
            merge=True,
        )


def delete_document_meta(user_email: str, filename: str) -> None:
    """Remove a document's metadata record from Firestore."""
    db = firestore.client()
    db.collection(COLLECTION_NAME).document(doc_id_for(user_email, filename)).delete()


def backfill_legacy_documents(user_email: str) -> list[dict]:
    """Lazily populate user_documents from existing document_chunks for legacy users."""
    db = firestore.client()
    chunks_stream = (
        db.collection("document_chunks")
        .where(filter=FieldFilter("user_email", "==", user_email))
        .stream()
    )

    grouped: dict[str, dict] = {}
    for doc in chunks_stream:
        data = doc.to_dict()
        filename = data.get("filename") or data.get("document_name")
        if not filename:
            continue

        entry = grouped.setdefault(
            filename,
            {
                "user_email": user_email,
                "filename": filename,
                "name": data.get("document_name") or filename,
                "type": data.get("doc_type", "pdf"),
                "source_url": data.get("source_url", ""),
                "size": 0,
                "char_count": 0,
                "chunk_count": 0,
                "statuses": set(),
                "error": None,
                "embedding_model": data.get("embedding_model"),
                "created_at": data.get("created_at") or datetime.now(timezone.utc),
            },
        )
        entry["chunk_count"] += 1
        entry["char_count"] += data.get("char_count", len(data.get("text", "")))
        status = data.get("status", "new")
        entry["statuses"].add(status)
        if status == "embedding_failed" and data.get("error"):
            entry["error"] = data.get("error")

    if not grouped:
        return []

    batch = db.batch()
    now = datetime.now(timezone.utc)
    results = []
    for filename, info in grouped.items():
        statuses = info.pop("statuses")
        if "embedding_failed" in statuses:
            derived_status = "error"
        elif "new" in statuses:
            derived_status = "processing"
        else:
            derived_status = "ready"

        record = {
            **info,
            "status": derived_status,
            "updated_at": now,
        }
        doc_ref = db.collection(COLLECTION_NAME).document(doc_id_for(user_email, filename))
        batch.set(doc_ref, record, merge=True)
        results.append(record)

    batch.commit()
    logger.info("[DocStore] Backfilled %d legacy documents for %s", len(results), user_email)
    return results


def list_user_documents(user_email: str) -> list[dict]:
    """Return all document metadata entries for a user, sorted newest first."""
    db = firestore.client()
    docs = list(
        db.collection(COLLECTION_NAME)
        .where(filter=FieldFilter("user_email", "==", user_email))
        .stream()
    )

    if not docs:
        raw_docs = backfill_legacy_documents(user_email)
    else:
        raw_docs = [doc.to_dict() for doc in docs]

    formatted = []
    for item in raw_docs:
        created_at = item.get("created_at")
        created_ts = created_at.timestamp() if hasattr(created_at, "timestamp") else 0.0
        formatted.append(
            {
                "name": item.get("name") or item.get("filename", "Document"),
                "filename": item.get("filename", ""),
                "type": item.get("type", "pdf"),
                "source_url": item.get("source_url", ""),
                "size": item.get("size", 0),
                "char_count": item.get("char_count", 0),
                "chunk_count": item.get("chunk_count", 0),
                "created": created_ts,
                "status": item.get("status", "ready"),
                "error": item.get("error"),
                "embedding_model": item.get("embedding_model"),
            }
        )

    formatted.sort(key=lambda x: x["created"], reverse=True)
    return formatted


def refresh_document_status(user_email: str, filename: str, target_model: str) -> str:
    """Recompute a document's status from its chunks in Firestore and update metadata."""
    db = firestore.client()
    chunks = (
        db.collection("document_chunks")
        .where(filter=FieldFilter("user_email", "==", user_email))
        .where(filter=FieldFilter("filename", "==", filename))
        .select(["status", "error", "embedding_model"])
        .stream()
    )

    has_failed = False
    has_new = False
    has_processed = False
    last_error = None
    models_seen = set()

    for doc in chunks:
        data = doc.to_dict()
        status = data.get("status", "new")
        if status == "embedding_failed":
            has_failed = True
            last_error = data.get("error") or last_error
        elif status == "new":
            has_new = True
        elif status == "processed":
            has_processed = True
            if data.get("embedding_model"):
                models_seen.add(data["embedding_model"])

    if has_failed:
        final_status = "error"
    elif has_new:
        final_status = "processing"
    elif has_processed:
        final_status = "ready"
    else:
        final_status = "ready"

    model_used = target_model if target_model in models_seen else (next(iter(models_seen), None))
    update_document_status(
        user_email=user_email,
        filename=filename,
        status=final_status,
        error=last_error if has_failed else None,
        embedding_model=model_used,
    )
    return final_status
