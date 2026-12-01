"""Document upload endpoint with size validation, path sanitization, and Firestore metadata."""
import logging
import os
import re
import tempfile

import pdfplumber
from fastapi import APIRouter, BackgroundTasks, Depends, File, HTTPException, UploadFile
from fastapi.concurrency import run_in_threadpool
from firebase_admin import firestore
from google.cloud.firestore_v1.base_query import FieldFilter

from api.deps import verify_token
from api.routes.documents import invalidate_user_doc_cache
from services.chunker import chunk_and_save
from services.document_store import upsert_document
from services.embedding_scheduler import process_pending_chunks
from services.html_cleaner import clean_html

logger = logging.getLogger(__name__)
router = APIRouter()

DATA_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "data"
)
MAX_UPLOAD_BYTES = int(os.environ.get("MAX_UPLOAD_MB", "20")) * 1024 * 1024
ALLOWED_EXTENSIONS = {".pdf", ".txt", ".md", ".html", ".htm"}


def _sanitize_filename(raw_name: str) -> str:
    base = os.path.basename((raw_name or "document").strip())
    cleaned = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", base).strip(" .")
    return cleaned or "document.txt"


def _ingest_upload_sync(
    content: bytes,
    filename: str,
    mime: str,
    user_email: str,
) -> dict:
    ext = os.path.splitext(filename)[1].lower()
    if ext and ext not in ALLOWED_EXTENSIONS:
        raise HTTPException(
            status_code=415,
            detail=f"Unsupported file type '{ext}'. Supported: PDF, TXT, MD, HTML.",
        )

    extracted_text = ""
    doc_type = "text"

    if "pdf" in mime or ext == ".pdf":
        doc_type = "pdf"
        fd, temp_path = tempfile.mkstemp(suffix=".pdf")
        try:
            os.close(fd)
            with open(temp_path, "wb") as tmp_file:
                tmp_file.write(content)

            with pdfplumber.open(temp_path) as pdf:
                pages_text: list[str] = []
                for i, page in enumerate(pdf.pages):
                    text = page.extract_text()
                    if text:
                        pages_text.append(f"--- Page {i + 1} ---\n{text}")
                extracted_text = "\n\n".join(pages_text)
        except Exception as exc:
            logger.error("[UPLOAD] PDF extraction error for '%s': %s", filename, exc)
            raise HTTPException(
                status_code=422,
                detail=f"Could not extract text from PDF ({type(exc).__name__}): {str(exc)}",
            )
        finally:
            if os.path.exists(temp_path):
                os.remove(temp_path)
    else:
        decoded = content.decode("utf-8", errors="replace")
        if "html" in mime or ext in (".html", ".htm") or decoded.lstrip().startswith("<"):
            doc_type = "html"
            extracted_text = clean_html(decoded)
        else:
            doc_type = "text"
            extracted_text = decoded

    if not extracted_text.strip():
        raise HTTPException(
            status_code=422,
            detail="No readable text could be extracted from this file (scanned image PDFs require OCR).",
        )

    # Save local copy safely (persists on Vultr VPS; metadata lives in Firestore)
    user_dir = os.path.join(DATA_DIR, user_email)
    os.makedirs(user_dir, exist_ok=True)
    filepath = os.path.join(user_dir, filename)
    with open(filepath, "w", encoding="utf-8") as f:
        f.write(f"<!-- Title: {filename} -->\n\n")
        f.write(extracted_text)

    # Wipe previous chunks for this filename before re-ingestion
    db = firestore.client()
    chunks_ref = db.collection("document_chunks")
    existing_docs = (
        chunks_ref.where(filter=FieldFilter("user_email", "==", user_email))
        .where(filter=FieldFilter("filename", "==", filename))
        .stream()
    )

    batch = db.batch()
    deleted_count = 0
    for doc in existing_docs:
        batch.delete(doc.reference)
        deleted_count += 1
        if deleted_count % 400 == 0:
            batch.commit()
            batch = db.batch()
    if deleted_count % 400 != 0:
        batch.commit()

    chunk_count = chunk_and_save(
        text=extracted_text,
        document_name=filename,
        user_email=user_email,
        filename=filename,
        source_url=f"local://{user_email}/{filename}",
        doc_type=doc_type,
    )

    upsert_document(
        user_email=user_email,
        filename=filename,
        name=filename,
        doc_type=doc_type,
        source_url=f"local://{user_email}/{filename}",
        size=len(content),
        char_count=len(extracted_text),
        chunk_count=chunk_count,
        status="processing",
        error=None,
    )

    return {
        "message": "Document processed and queued for embedding",
        "filename": filename,
        "doc_type": doc_type,
        "char_count": len(extracted_text),
        "chunk_count": chunk_count,
    }


@router.post("/upload")
async def upload_document(
    background_tasks: BackgroundTasks,
    document: UploadFile = File(...),
    user_token: dict = Depends(verify_token),
):
    user_email = user_token.get("email")
    if not user_email:
        raise HTTPException(status_code=400, detail="User email not found in token")

    filename = _sanitize_filename(document.filename or "document")
    mime = (document.content_type or "").lower()

    # Stream-read with size guard to prevent OOM on memory-constrained servers
    chunks_bytes = []
    total_bytes = 0
    while True:
        block = await document.read(1024 * 1024)
        if not block:
            break
        total_bytes += len(block)
        if total_bytes > MAX_UPLOAD_BYTES:
            raise HTTPException(
                status_code=413,
                detail=f"File exceeds maximum allowed size of {MAX_UPLOAD_BYTES // (1024 * 1024)} MB.",
            )
        chunks_bytes.append(block)

    content = b"".join(chunks_bytes)
    if not content:
        raise HTTPException(status_code=400, detail="Uploaded file is empty.")

    invalidate_user_doc_cache(user_email)
    result = await run_in_threadpool(
        _ingest_upload_sync, content, filename, mime, user_email
    )
    background_tasks.add_task(process_pending_chunks)
    return result
