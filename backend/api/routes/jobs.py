"""Background job trigger endpoint secured via CRON_SECRET."""
import logging
import os

from fastapi import APIRouter, Header, HTTPException
from fastapi.concurrency import run_in_threadpool

from services.embedding_scheduler import process_pending_chunks

router = APIRouter(tags=["Jobs"])
logger = logging.getLogger(__name__)


@router.post("/jobs/process-embeddings")
async def trigger_embedding_job(x_job_token: str | None = Header(None)):
    """Trigger pending chunk embedding manually or via external cron."""
    cron_secret = os.environ.get("CRON_SECRET", "").strip()
    allow_unauth = os.environ.get("ALLOW_UNAUTH_JOBS", "").lower() == "true"

    if cron_secret:
        if x_job_token != cron_secret:
            logger.warning("Unauthorized attempt to trigger embedding job.")
            raise HTTPException(status_code=403, detail="Unauthorized")
    elif not allow_unauth:
        logger.warning("Embedding job rejected because CRON_SECRET is not configured.")
        raise HTTPException(
            status_code=403,
            detail="CRON_SECRET is not configured on the server.",
        )

    try:
        logger.info("External trigger received for embedding job.")
        result = await run_in_threadpool(process_pending_chunks)
        return {
            "status": "success",
            "message": "Embedding job completed",
            "data": result,
        }
    except Exception as exc:
        logger.exception("Error during embedding job execution")
        raise HTTPException(status_code=500, detail=str(exc))
