"""Shared Google Gemini SDK client configuration."""
import os
from dotenv import load_dotenv
from google import genai

_ENV_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".env")
load_dotenv(dotenv_path=_ENV_PATH)

_cached_key: str | None = None
_cached_client: genai.Client | None = None


def get_gemini_client() -> genai.Client:
    """Return a cached Gemini API client, refreshing if GEMINI_API_KEY changes."""
    global _cached_key, _cached_client

    load_dotenv(dotenv_path=_ENV_PATH, override=False)
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key or api_key == "your_gemini_api_key_here":
        raise ValueError("GEMINI_API_KEY is not configured. Add it to your environment or backend/.env.")

    if _cached_client is None or _cached_key != api_key:
        _cached_client = genai.Client(api_key=api_key)
        _cached_key = api_key

    return _cached_client
