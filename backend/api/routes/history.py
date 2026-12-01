"""Chat session history endpoints."""
from fastapi import APIRouter, Depends, HTTPException
from fastapi.concurrency import run_in_threadpool
from firebase_admin import firestore
from google.cloud.firestore_v1.base_query import FieldFilter

from api.deps import verify_token

router = APIRouter()


def _get_sessions_sync(user_email: str) -> list[dict]:
    db = firestore.client()
    docs = (
        db.collection("chat_history")
        .where(filter=FieldFilter("user_email", "==", user_email))
        .order_by("timestamp", direction=firestore.Query.DESCENDING)
        .limit(100)
        .stream()
    )

    seen: set[str] = set()
    sessions = []
    for doc in docs:
        data = doc.to_dict()
        sid = data.get("session_id")
        if sid and sid not in seen:
            seen.add(sid)
            ts = data.get("timestamp")
            sessions.append(
                {
                    "session_id": sid,
                    "title": data.get("title", "Untitled Chat"),
                    "timestamp": ts.isoformat() if hasattr(ts, "isoformat") else str(ts),
                }
            )
    return sessions


def _get_messages_sync(user_email: str, session_id: str) -> list[dict]:
    db = firestore.client()
    docs = (
        db.collection("chat_history")
        .where(filter=FieldFilter("user_email", "==", user_email))
        .where(filter=FieldFilter("session_id", "==", session_id))
        .order_by("timestamp", direction=firestore.Query.DESCENDING)
        .limit(50)
        .stream()
    )

    messages = []
    for doc in docs:
        data = doc.to_dict()
        ts = data.get("timestamp")
        messages.append(
            {
                "query": data.get("query", ""),
                "reply": data.get("reply", ""),
                "sources": data.get("sources", []),
                "attachment": data.get("attachment"),
                "timestamp": ts.isoformat() if hasattr(ts, "isoformat") else str(ts),
            }
        )

    messages.reverse()
    return messages


def _delete_session_sync(user_email: str, session_id: str) -> int:
    db = firestore.client()
    docs = (
        db.collection("chat_history")
        .where(filter=FieldFilter("user_email", "==", user_email))
        .where(filter=FieldFilter("session_id", "==", session_id))
        .stream()
    )

    batch = db.batch()
    count = 0
    for doc in docs:
        batch.delete(doc.reference)
        count += 1
        if count % 400 == 0:
            batch.commit()
            batch = db.batch()

    if count % 400 != 0:
        batch.commit()
    return count


@router.get("/chats")
async def get_chat_sessions(user_token: dict = Depends(verify_token)):
    user_email = user_token.get("email")
    if not user_email:
        raise HTTPException(status_code=400, detail="User email not found in token")

    sessions = await run_in_threadpool(_get_sessions_sync, user_email)
    return {"sessions": sessions}


@router.get("/chats/{session_id}")
async def get_session_messages(session_id: str, user_token: dict = Depends(verify_token)):
    user_email = user_token.get("email")
    if not user_email:
        raise HTTPException(status_code=400, detail="User email not found in token")

    messages = await run_in_threadpool(_get_messages_sync, user_email, session_id)
    return {"messages": messages}


@router.delete("/chats/{session_id}")
async def delete_chat_session(session_id: str, user_token: dict = Depends(verify_token)):
    user_email = user_token.get("email")
    if not user_email:
        raise HTTPException(status_code=400, detail="User email not found in token")

    count = await run_in_threadpool(_delete_session_sync, user_email, session_id)
    return {"message": f"Deleted {count} messages for session {session_id}"}
