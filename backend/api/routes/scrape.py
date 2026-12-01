"""Web scraping endpoint with SSRF protection, size limits, and Firestore metadata."""
import io
import ipaddress
import logging
import os
import re
import socket
from urllib.parse import urljoin, urlparse

import pdfplumber
import requests
from bs4 import BeautifulSoup
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from fastapi.concurrency import run_in_threadpool
from firebase_admin import firestore
from google.cloud.firestore_v1.base_query import FieldFilter
from pydantic import BaseModel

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
MAX_SCRAPE_BYTES = int(os.environ.get("MAX_SCRAPE_MB", "10")) * 1024 * 1024


class ScrapeRequest(BaseModel):
    url: str


def sanitize_filename(url: str) -> str:
    parsed = urlparse(url)
    name = parsed.netloc + parsed.path
    name = re.sub(r"[^\w\-_.]", "_", name)
    name = name.strip("_")[:100]
    return (name or "scraped_page") + ".html"


def _validate_public_url(url: str) -> str:
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise HTTPException(status_code=400, detail="Invalid URL. Must use http:// or https://")

    hostname = parsed.hostname
    if not hostname:
        raise HTTPException(status_code=400, detail="URL hostname is missing")

    if hostname.lower() in {"localhost", "127.0.0.1", "::1"}:
        raise HTTPException(status_code=400, detail="Localhost URLs are not permitted")

    try:
        addr_info = socket.getaddrinfo(hostname, None)
    except socket.gaierror as exc:
        raise HTTPException(status_code=400, detail=f"Could not resolve hostname: {exc}")

    for _, _, _, _, sockaddr in addr_info:
        ip_str = sockaddr[0].split("%")[0]
        ip_obj = ipaddress.ip_address(ip_str)
        if (
            ip_obj.is_private
            or ip_obj.is_loopback
            or ip_obj.is_link_local
            or ip_obj.is_multicast
            or ip_obj.is_reserved
            or ip_obj.is_unspecified
        ):
            raise HTTPException(
                status_code=400,
                detail="Access to private or internal network addresses is not permitted",
            )

    return url


def _fetch_safe_url(url: str) -> tuple[str, str, bytes]:
    current_url = _validate_public_url(url)
    headers = {"User-Agent": "Mozilla/5.0 (compatible; AI-Research-Assistant/1.0)"}

    for _ in range(5):  # follow up to 5 validated redirects
        resp = requests.get(
            current_url,
            timeout=12,
            headers=headers,
            stream=True,
            allow_redirects=False,
        )
        if resp.is_redirect or resp.is_permanent_redirect:
            location = resp.headers.get("Location")
            resp.close()
            if not location:
                break
            current_url = _validate_public_url(urljoin(current_url, location))
            continue

        resp.raise_for_status()
        content_type = resp.headers.get("Content-Type", "").lower()
        chunks = []
        total = 0
        for block in resp.iter_content(chunk_size=262144):
            if not block:
                continue
            total += len(block)
            if total > MAX_SCRAPE_BYTES:
                resp.close()
                raise HTTPException(
                    status_code=413,
                    detail=f"Remote content exceeds {MAX_SCRAPE_BYTES // (1024 * 1024)} MB limit.",
                )
            chunks.append(block)
        resp.close()
        return current_url, content_type, b"".join(chunks)

    raise HTTPException(status_code=400, detail="Too many redirects while fetching URL")


def _scrape_and_ingest_sync(raw_url: str, user_email: str) -> dict:
    url = raw_url.strip()
    if not url:
        raise HTTPException(status_code=400, detail="URL is required")
    if not url.startswith(("http://", "https://")):
        url = "https://" + url

    try:
        final_url, content_type, content_bytes = _fetch_safe_url(url)
    except HTTPException:
        raise
    except requests.exceptions.RequestException as exc:
        raise HTTPException(status_code=400, detail=f"Failed to fetch URL: {str(exc)}")

    is_pdf = "application/pdf" in content_type or final_url.lower().endswith(".pdf")
    title = urlparse(final_url).netloc

    if is_pdf:
        try:
            with pdfplumber.open(io.BytesIO(content_bytes)) as pdf:
                pages_text = []
                for i, page in enumerate(pdf.pages):
                    page_text = page.extract_text()
                    if page_text:
                        pages_text.append(f"--- Page {i + 1} ---\n{page_text}")
                text = "\n\n".join(pages_text)
                last_seg = urlparse(final_url).path.split("/")[-1]
                title = f"PDF: {last_seg or urlparse(final_url).netloc}"
        except Exception as exc:
            raise HTTPException(status_code=422, detail=f"Failed to extract PDF from URL: {str(exc)}")
        doc_type = "pdf"
    else:
        html_str = content_bytes.decode("utf-8", errors="replace")
        soup = BeautifulSoup(html_str, "lxml")
        if soup.title and soup.title.string:
            title = soup.title.string.strip()
        text = clean_html(html_str)
        doc_type = "web"

    if not text.strip():
        raise HTTPException(status_code=422, detail="No readable text could be extracted from that URL.")

    user_dir = os.path.join(DATA_DIR, user_email)
    os.makedirs(user_dir, exist_ok=True)
    filename = sanitize_filename(final_url)
    filepath = os.path.join(user_dir, filename)

    with open(filepath, "w", encoding="utf-8") as f:
        f.write(f"<!-- Scraped from: {final_url} -->\n")
        f.write(f"<!-- Title: {title} -->\n\n")
        f.write(text)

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
        text=text,
        document_name=title,
        user_email=user_email,
        filename=filename,
        source_url=final_url,
        doc_type=doc_type,
    )

    upsert_document(
        user_email=user_email,
        filename=filename,
        name=title,
        doc_type=doc_type,
        source_url=final_url,
        size=len(content_bytes),
        char_count=len(text),
        chunk_count=chunk_count,
        status="processing",
        error=None,
    )

    return {
        "message": "Page scraped successfully",
        "url": final_url,
        "title": title,
        "filename": filename,
        "doc_type": doc_type,
        "char_count": len(text),
        "chunk_count": chunk_count,
    }


@router.post("/scrape")
async def scrape_url(
    payload: ScrapeRequest,
    background_tasks: BackgroundTasks,
    user_token: dict = Depends(verify_token),
):
    user_email = user_token.get("email")
    if not user_email:
        raise HTTPException(status_code=400, detail="User email not found in token")

    invalidate_user_doc_cache(user_email)
    result = await run_in_threadpool(_scrape_and_ingest_sync, payload.url, user_email)
    background_tasks.add_task(process_pending_chunks)
    return result
