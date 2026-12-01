import logging
import os
from contextlib import asynccontextmanager
from datetime import datetime, timezone

from dotenv import load_dotenv
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

env_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
load_dotenv(dotenv_path=env_path)

from api.routes import chat, documents, history, jobs, scrape, upload
from core.firebase import init_firebase

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)

DEFAULT_ORIGINS = [
    "https://ai-research-assistant-3d978.web.app",
    "https://ai-research-assistant-3d978.firebaseapp.com",
    "http://localhost:5173",
    "http://localhost:3000",
]
extra_origins = [
    o.strip()
    for o in os.environ.get("CORS_ORIGINS", "").split(",")
    if o.strip()
]
ALLOWED_ORIGINS = list(dict.fromkeys(DEFAULT_ORIGINS + extra_origins))


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("Initializing AI Research Assistant Backend...")
    try:
        init_firebase()
        logger.info("Firebase initialized successfully.")
    except Exception as exc:
        logger.error("Failed to initialize Firebase: %s", exc)

    yield
    logger.info("Application shutting down.")


app = FastAPI(
    title="AI Research Assistant API",
    description="Production-ready FastAPI backend",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def add_security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["Cross-Origin-Opener-Policy"] = "same-origin-allow-popups"
    response.headers["Cross-Origin-Embedder-Policy"] = "unsafe-none"
    return response


app.include_router(upload.router, prefix="/api")
app.include_router(documents.router, prefix="/api")
app.include_router(scrape.router, prefix="/api")
app.include_router(chat.router, prefix="/api")
app.include_router(history.router, prefix="/api")
app.include_router(jobs.router, prefix="/api")


@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    origin = request.headers.get("origin", "")
    logger.exception("Unhandled error on %s %s: %s", request.method, request.url, exc)
    headers = {}
    if origin in ALLOWED_ORIGINS:
        headers = {
            "Access-Control-Allow-Origin": origin,
            "Access-Control-Allow-Credentials": "true",
        }
    return JSONResponse(
        status_code=500,
        content={"detail": "Internal server error. Please check backend logs."},
        headers=headers,
    )


@app.get("/")
async def health_check():
    """Health check endpoint for Render / Vultr / Uptime monitors."""
    return {
        "status": "healthy",
        "service": "AI Research Assistant API",
        "utc_time": datetime.now(timezone.utc).isoformat(),
    }


if __name__ == "__main__":
    import uvicorn

    port = int(os.environ.get("PORT", 10000))
    logger.info("Starting server on port %s", port)
    uvicorn.run(app, host="0.0.0.0", port=port)
