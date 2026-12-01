"""Chat API route handling RAG document Q&A, scoped vector search, history, and search fallback."""
import logging
import re
import uuid
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from fastapi.concurrency import run_in_threadpool
from firebase_admin import firestore
from google.cloud.firestore_v1.base_query import FieldFilter
from google.cloud.firestore_v1.base_vector_query import DistanceMeasure
from pydantic import BaseModel

from api.deps import verify_token
from services.document_store import list_user_documents
from services.embedder import generate_embedding
from services.llm import LLMServiceError, generate_answer

logger = logging.getLogger(__name__)
router = APIRouter()

VECTOR_DISTANCE_THRESHOLD = 0.45  # cosine similarity >= 0.55
SCORE_THRESHOLD = 0.55

STOP_WORDS = {
    "please", "can", "you", "tell", "me", "the", "a", "an", "is", "are",
    "what", "how", "why", "when", "who", "does", "do", "this", "that",
    "summarize", "summary", "explain", "describe", "about", "and", "or",
    "pdf", "url", "web", "doc", "document", "file", "also", "ok", "okay",
    "in", "short", "brief", "briefly", "give", "overview", "of", "for", "to",
}

SUMMARIZE_KEYWORDS = {
    "summarize", "summary", "overview", "what is",
    "explain", "describe", "this", "about", "tell me",
}

CONVERSATIONAL_PATTERNS = {
    "hi", "hello", "hey", "how are you", "thanks", "thank you",
    "ok", "okay", "great", "cool", "bye", "goodbye", "who are you",
    "what can you do", "help", "what are you",
}

INTERNAL_KNOWLEDGE_PATTERNS = {
    "who are you", "what are you", "what can you do", "tell me a joke",
    "how are you", "what is your name", "help me", "what do you do",
    "introduce yourself", "tell me about yourself",
}

NO_CONTEXT_PHRASES = (
    "does not contain information",
    "not in the context",
    "context does not",
    "provided context does not",
)


class ChatRequest(BaseModel):
    message: str
    session_id: Optional[str] = None
    active_context: Optional[str] = None
    attachment_meta: Optional[dict] = None


def extract_keywords(query: str) -> list[str]:
    words = re.findall(r"[a-zA-Z0-9]{3,}", query.lower())
    return [w for w in words if w not in STOP_WORDS]


def _chunk_from_doc(doc, score: float = 1.0) -> dict:
    data = doc.to_dict()
    return {
        "id": doc.id,
        "text": data.get("text", ""),
        "document_name": data.get("document_name", "Unknown"),
        "filename": data.get("filename", ""),
        "page_number": data.get("page_number", 1),
        "source_url": data.get("source_url", ""),
        "chunk_index": data.get("chunk_index", 0),
        "created_at": data.get("created_at"),
        "score": score,
        "doc_type": data.get("doc_type", "pdf"),
    }


def _fetch_file_chunks(chunks_ref, user_email: str, filename: str, limit: int = 8) -> list[dict]:
    """Fetch chunks for a specific document sorted by chunk_index."""
    docs = (
        chunks_ref.where(filter=FieldFilter("user_email", "==", user_email))
        .where(filter=FieldFilter("filename", "==", filename))
        .where(filter=FieldFilter("status", "==", "processed"))
        .stream()
    )
    chunks = [_chunk_from_doc(doc, score=1.0) for doc in docs]
    chunks.sort(key=lambda c: c.get("chunk_index", 0))
    return chunks[:limit]


def _vector_search_chunks(
    chunks_ref,
    user_email: str,
    query_embedding: list[float],
    filename: Optional[str] = None,
    limit: int = 5,
    distance_threshold: float = VECTOR_DISTANCE_THRESHOLD,
) -> list[dict]:
    """Run Firestore vector search, optionally scoped to a single filename."""
    query = chunks_ref.where(filter=FieldFilter("user_email", "==", user_email)).where(
        filter=FieldFilter("status", "==", "processed")
    )
    if filename:
        query = query.where(filter=FieldFilter("filename", "==", filename))

    results = []
    for doc in query.find_nearest(
        vector_field="embedding",
        query_vector=query_embedding,
        distance_measure=DistanceMeasure.COSINE,
        limit=limit,
        distance_threshold=distance_threshold,
        distance_result_field="vector_distance",
    ).stream():
        data = doc.to_dict()
        distance = float(data.get("vector_distance", 1.0))
        results.append(_chunk_from_doc(doc, score=max(0.0, 1.0 - distance)))
    return results


def _find_best_doc_match(user_docs: list[dict], keywords: list[str]) -> Optional[str]:
    if not keywords or not user_docs:
        return None
    best_filename = None
    best_score = 0
    for doc in user_docs:
        if doc.get("status") != "ready":
            continue
        combined = f"{doc.get('filename', '')} {doc.get('name', '')}".lower()
        score = sum(1 for kw in keywords if kw in combined)
        if score > best_score:
            best_score = score
            best_filename = doc.get("filename")
    return best_filename if best_score >= 1 else None


def _fetch_session_history(db, user_email: str, session_id: Optional[str], limit: int = 6) -> list[dict]:
    if not session_id:
        return []
    try:
        docs = (
            db.collection("chat_history")
            .where(filter=FieldFilter("user_email", "==", user_email))
            .where(filter=FieldFilter("session_id", "==", session_id))
            .order_by("timestamp", direction=firestore.Query.DESCENDING)
            .limit(limit)
            .stream()
        )
        turns = []
        for doc in docs:
            d = doc.to_dict()
            turns.append({"query": d.get("query", ""), "reply": d.get("reply", "")})
        turns.reverse()
        return turns
    except Exception as exc:
        logger.warning("[CHAT] Could not fetch session history: %s", exc)
        return []


def _process_chat_sync(payload: ChatRequest, user_email: str) -> dict:
    user_query = (payload.message or "").strip()
    if not user_query and not payload.active_context:
        raise HTTPException(status_code=400, detail="Message/Context cannot be empty")

    db = firestore.client()
    history = _fetch_session_history(db, user_email, payload.session_id)
    query_lower = user_query.lower().strip()

    # Early exit for pure greetings / meta questions with no attachment
    is_conversational = (
        not payload.attachment_meta
        and len(user_query) < 60
        and any(query_lower == p or query_lower.startswith(p + " ") for p in CONVERSATIONAL_PATTERNS)
    ) or (query_lower in CONVERSATIONAL_PATTERNS and not payload.attachment_meta)

    if is_conversational:
        llm_reply = generate_answer(
            user_query, [], history=history, conversational=True
        )
        session_id = payload.session_id or str(uuid.uuid4())
        db.collection("chat_history").add(
            {
                "session_id": session_id,
                "user_email": user_email,
                "query": user_query,
                "attachment": None,
                "reply": llm_reply,
                "sources": [],
                "timestamp": datetime.now(timezone.utc),
                "title": user_query[:60].strip() or "Chat",
            }
        )
        return {"reply": llm_reply, "session_id": session_id, "context_chunks": []}

    chunks_ref = db.collection("document_chunks")
    active_filename = None
    if payload.attachment_meta:
        active_filename = (
            payload.attachment_meta.get("filename")
            or payload.attachment_meta.get("name")
            or ""
        ).strip() or None

    keywords = extract_keywords(user_query)
    is_summary_query = any(kw in query_lower for kw in SUMMARIZE_KEYWORDS)
    query_for_search = user_query
    if payload.active_context:
        query_for_search += f"\n\nContext Fragment:\n{payload.active_context}"

    top_chunks: list[dict] = []

    if active_filename:
        # PATH A: Explicit document attached
        if is_summary_query and len(keywords) <= 2:
            top_chunks = _fetch_file_chunks(chunks_ref, user_email, active_filename, limit=6)
        else:
            try:
                query_embedding = generate_embedding(query_for_search, task_type="RETRIEVAL_QUERY")
                if query_embedding:
                    top_chunks = _vector_search_chunks(
                        chunks_ref,
                        user_email,
                        query_embedding,
                        filename=active_filename,
                        limit=5,
                        distance_threshold=0.60,
                    )
            except Exception as exc:
                logger.warning("[CHAT] Scoped vector search failed, falling back to file chunks: %s", exc)

            if not top_chunks:
                top_chunks = _fetch_file_chunks(chunks_ref, user_email, active_filename, limit=6)
    else:
        # PATH B: No explicit attachment — match user doc metadata or run global vector search
        user_docs = list_user_documents(user_email)
        ready_docs = [d for d in user_docs if d.get("status") == "ready"]

        if ready_docs:
            matched_filename = _find_best_doc_match(ready_docs, keywords)
            if matched_filename and is_summary_query:
                top_chunks = _fetch_file_chunks(chunks_ref, user_email, matched_filename, limit=6)
            elif is_summary_query and not keywords:
                recent_filename = ready_docs[0].get("filename")
                if recent_filename:
                    top_chunks = _fetch_file_chunks(chunks_ref, user_email, recent_filename, limit=6)
            else:
                try:
                    query_embedding = generate_embedding(query_for_search, task_type="RETRIEVAL_QUERY")
                except Exception as exc:
                    raise HTTPException(
                        status_code=502,
                        detail=f"Could not generate query embedding: {str(exc)}",
                    )

                if query_embedding:
                    try:
                        top_chunks = _vector_search_chunks(
                            chunks_ref,
                            user_email,
                            query_embedding,
                            filename=matched_filename,
                            limit=5,
                            distance_threshold=VECTOR_DISTANCE_THRESHOLD,
                        )
                    except Exception as exc:
                        logger.warning("[CHAT] Vector search failed: %s", exc)
                        top_chunks = []

                    if not top_chunks and matched_filename:
                        top_chunks = _fetch_file_chunks(
                            chunks_ref, user_email, matched_filename, limit=5
                        )

    quality_chunks = [c for c in top_chunks if c.get("score", 0.0) >= SCORE_THRESHOLD]

    word_count = len(user_query.split())
    is_internal_knowledge = any(
        query_lower.startswith(p) or query_lower == p
        for p in INTERNAL_KNOWLEDGE_PATTERNS
    )

    needs_search = (
        not quality_chunks
        and not active_filename
        and (word_count >= 3 or len(keywords) >= 1)
        and not is_internal_knowledge
        and not history
    )

    llm_reply = generate_answer(
        query_for_search,
        quality_chunks,
        use_search=needs_search,
        history=history,
    )

    # Silent fallback to Google Search if document context lacked the answer
    if (
        not needs_search
        and not active_filename
        and word_count >= 3
        and not is_internal_knowledge
        and any(p in llm_reply.lower() for p in NO_CONTEXT_PHRASES)
    ):
        logger.info("[CHAT] Document context insufficient; falling back to Google Search.")
        needs_search = True
        llm_reply = generate_answer(
            query_for_search, [], use_search=True, history=history
        )

    if needs_search:
        safe_sources = [{"is_google": True, "document_name": "Google Search"}]
    else:
        broad_overview_words = {
            "summarize", "summary", "brief", "overview",
            "explain", "describe", "tell me about",
        }
        is_summary = (
            any(kw in query_lower for kw in broad_overview_words)
            and word_count >= 3
        )
        safe_sources = []
        seen_docs = set()
        for c in quality_chunks:
            doc_name = c.get("document_name", "Unknown Document")
            if doc_name in seen_docs:
                continue
            seen_docs.add(doc_name)
            entry = {
                "document_name": doc_name,
                "doc_type": c.get("doc_type", "pdf"),
                "page_number": c.get("page_number"),
                "is_summary": is_summary,
            }
            if c.get("source_url") and c.get("doc_type") == "web":
                entry["source_url"] = c.get("source_url")
            safe_sources.append(entry)

        if any(p in llm_reply.lower() for p in NO_CONTEXT_PHRASES):
            safe_sources = []

    session_id = payload.session_id or str(uuid.uuid4())
    now = datetime.now(timezone.utc)
    db.collection("chat_history").add(
        {
            "session_id": session_id,
            "user_email": user_email,
            "query": user_query,
            "attachment": payload.attachment_meta,
            "reply": llm_reply,
            "sources": safe_sources,
            "timestamp": now,
            "title": user_query[:60].strip() or "New Chat",
        }
    )

    return {
        "reply": llm_reply,
        "session_id": session_id,
        "context_chunks": safe_sources,
    }


@router.post("/chat")
async def chat_with_docs(payload: ChatRequest, user_token: dict = Depends(verify_token)):
    user_email = user_token.get("email")
    if not user_email:
        raise HTTPException(status_code=400, detail="User email not found in token")

    try:
        return await run_in_threadpool(_process_chat_sync, payload, user_email)
    except LLMServiceError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc))
