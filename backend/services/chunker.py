"""Shared document chunking service.

Splits extracted text with RecursiveCharacterTextSplitter and writes chunks to
Firestore in batches of 400 with status='new' for background embedding.
"""
import bisect
import re
from datetime import datetime, timezone
from langchain_text_splitters import RecursiveCharacterTextSplitter
from firebase_admin import firestore

CHUNK_SIZE = 1000
CHUNK_OVERLAP = 200
FIRESTORE_BATCH_LIMIT = 400


def _clean_text(text: str) -> str:
    """Fix common PDF extraction spacing artifacts without mangling identifiers."""
    text = re.sub(r"(?<=[^\s])([•·▸▪‣⁃])", r" \1", text)
    text = re.sub(r"([•·▸▪‣⁃])(?=[^\s])", r"\1 ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _build_page_index(text: str) -> tuple[list[int], list[int]]:
    """Precompute character offsets for '--- Page N ---' markers."""
    offsets: list[int] = []
    pages: list[int] = []
    for match in re.finditer(r"--- Page (\d+) ---", text):
        offsets.append(match.start())
        pages.append(int(match.group(1)))
    return offsets, pages


def _infer_page_number(
    text: str,
    chunk_text: str,
    offsets: list[int],
    pages: list[int],
    search_start: int,
) -> tuple[int, int]:
    """Locate the page number of chunk_text using precomputed page marker offsets."""
    if not offsets:
        return 1, search_start

    snippet = chunk_text[:80]
    pos = text.find(snippet, max(0, search_start - CHUNK_OVERLAP))
    if pos == -1:
        pos = text.find(snippet)
    if pos == -1:
        return 1, search_start

    idx = bisect.bisect_right(offsets, pos) - 1
    page_num = pages[idx] if idx >= 0 else 1
    return page_num, pos


def chunk_and_save(
    text: str,
    document_name: str,
    user_email: str,
    filename: str = "",
    source_url: str = "",
    doc_type: str = "pdf",
) -> int:
    """Split text into chunks and persist them to Firestore in batched writes."""
    cleaned = _clean_text(text)
    if not cleaned:
        return 0

    splitter = RecursiveCharacterTextSplitter(
        chunk_size=CHUNK_SIZE,
        chunk_overlap=CHUNK_OVERLAP,
        separators=["\n\n", "\n", " ", ""],
    )
    chunks = splitter.split_text(cleaned)
    if not chunks:
        return 0

    db = firestore.client()
    collection = db.collection("document_chunks")
    created_at = datetime.now(timezone.utc)
    offsets, pages = _build_page_index(cleaned)
    search_cursor = 0

    batch = db.batch()
    ops_in_batch = 0

    for idx, chunk_text in enumerate(chunks):
        page_number, search_cursor = _infer_page_number(
            cleaned, chunk_text, offsets, pages, search_cursor
        )

        doc_ref = collection.document()
        batch.set(
            doc_ref,
            {
                "text": chunk_text,
                "chunk_index": idx,
                "page_number": page_number,
                "document_name": document_name,
                "filename": filename or document_name,
                "source_url": source_url,
                "user_email": user_email,
                "doc_type": doc_type,
                "created_at": created_at,
                "status": "new",
                "char_count": len(chunk_text),
            },
        )
        ops_in_batch += 1

        if ops_in_batch >= FIRESTORE_BATCH_LIMIT:
            batch.commit()
            batch = db.batch()
            ops_in_batch = 0

    if ops_in_batch > 0:
        batch.commit()

    print(f"[Chunker] Saved {len(chunks)} chunks for '{document_name}' (batched)")
    return len(chunks)
