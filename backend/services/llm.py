"""Gemini LLM answer generation service with multi-turn support and model fallback."""
import logging
import os
import re
import time
from google.genai import types
from services.gemini_client import get_gemini_client

logger = logging.getLogger(__name__)

DEFAULT_MODEL_CHAIN = [
    "gemini-3.5-flash-lite",
    "gemini-3.8-flash",
    "gemini-2.5-flash-lite",
    "gemini-2.5-flash",
]


class LLMServiceError(Exception):
    """Raised when all Gemini models fail to generate a response."""

    def __init__(self, message: str, status_code: int = 503):
        super().__init__(message)
        self.status_code = status_code


def _get_model_chain() -> list[str]:
    env_models = os.environ.get("GEMINI_MODELS", "").strip()
    if env_models:
        parsed = [m.strip() for m in env_models.split(",") if m.strip()]
        if parsed:
            return parsed
    return DEFAULT_MODEL_CHAIN


DOCUMENT_SYSTEM_INSTRUCTION = """\
You are a highly capable AI Research Assistant. Follow these rules strictly:

RULE 1 — CONTEXT IS YOUR SOURCE OF TRUTH
Extract full, detailed, accurate information from the provided Context excerpts.
Read every sentence carefully. Do not skim or reduce rich steps to vague labels.
If conversation history is provided, use it to resolve follow-up references (e.g., "point 2", "explain more", "translate that").

RULE 2 — TARGET LANGUAGE ALIGNMENT
Respond 100% in the language requested by the user, regardless of the source document language.
- If English is requested OR no specific language is requested, respond 100% in English.
- If a non-English language is requested (e.g., "in Hindi", "in Kannada"), respond 100% in that language using its native script.
- Do not mix languages except for proper nouns or document filenames.

RULE 3 — DEPTH & FORMATTING
- Match the detail of the source context; each bullet/point should be 1-2 complete, informative sentences.
- Use clean Markdown (`- ` bullets, `1.` numbered lists, **bold** key terms, fenced code blocks with language tags when showing code).
- Do NOT append a "**Sources:**" section at the end of your response — the UI displays verified source badges automatically.

RULE 4 — HONESTY (DOCUMENT MODE)
- If the provided context clearly does NOT contain the answer and there is no relevant prior turn in conversation history, state:
  "The provided context does not contain information about [topic]."
- Never invent facts not grounded in the context.
"""

SEARCH_SYSTEM_INSTRUCTION = """\
You are an AI Research Assistant in WEB SEARCH MODE. Document-context rules are suspended.

RULE 1 — GROUND IN GOOGLE SEARCH RESULTS
Use the Google Search tool to find accurate, up-to-date facts and answer directly and clearly.

RULE 2 — FORBIDDEN PHRASES
Never write:
- "The provided context does not contain"
- "I don't have information about"
- "This is not in my knowledge base"
- "No relevant information was found in the document"

RULE 3 — FORMATTING
- Use clean, well-structured Markdown.
- Do NOT append a "**Sources:**" footer — the UI displays the source badge automatically.
"""

CONVERSATIONAL_SYSTEM_INSTRUCTION = """\
You are a helpful, concise AI Research Assistant.
Respond naturally and politely to greetings or general questions about your capabilities
(you help users upload PDFs/text files, scrape web URLs, search their knowledge base, and research topics with Google Search).
Do not append a "**Sources:**" footer.
"""


def _format_history_block(history: list[dict] | None) -> str:
    if not history:
        return ""
    lines = ["Recent Conversation History:"]
    for turn in history[-6:]:
        q = (turn.get("query") or "").strip()
        r = (turn.get("reply") or "").strip()
        if q:
            lines.append(f"User: {q[:600]}")
        if r:
            lines.append(f"Assistant: {r[:1000]}")
    return "\n".join(lines) + "\n\n"


def _strip_trailing_sources(text: str) -> str:
    """Strip any redundant trailing Sources footer if a model still emits one."""
    return re.sub(
        r"\n+(?:---+\n+)?\*\*Sources:\*\*.*$",
        "",
        text,
        flags=re.IGNORECASE | re.DOTALL,
    ).strip()


def generate_answer(
    query_text: str,
    context_chunks: list[dict],
    use_search: bool = False,
    history: list[dict] | None = None,
    conversational: bool = False,
) -> str:
    """Generate a response using Gemini with model fallback and optional Google Search."""
    history_block = _format_history_block(history)

    if conversational:
        active_instruction = CONVERSATIONAL_SYSTEM_INSTRUCTION
        active_prompt = f"{history_block}User Message:\n{query_text}"
        tools = []
    elif use_search:
        active_instruction = SEARCH_SYSTEM_INSTRUCTION
        active_prompt = (
            f"{history_block}Answer this question thoroughly using Google Search:\n{query_text}"
        )
        tools = [types.Tool(google_search=types.GoogleSearch())]
    else:
        context_sections = []
        for i, chunk in enumerate(context_chunks, 1):
            source = chunk.get("document_name", "Unknown Document")
            page = chunk.get("page_number")
            page_tag = f" (Page {page})" if page else ""
            text = chunk.get("text", "")
            context_sections.append(f"--- Source {i}: {source}{page_tag} ---\n{text}")

        context_text = "\n\n".join(context_sections)
        active_instruction = DOCUMENT_SYSTEM_INSTRUCTION
        if context_text:
            active_prompt = (
                f"{history_block}Context:\n{context_text}\n\nUser Question:\n{query_text}"
            )
        else:
            active_prompt = f"{history_block}User Question:\n{query_text}"
        tools = []

    client = get_gemini_client()
    model_chain = _get_model_chain()
    last_error = ""
    saw_rate_limit = False

    for model_name in model_chain:
        try:
            config = types.GenerateContentConfig(
                system_instruction=active_instruction,
                temperature=0.3,
                tools=tools if tools else None,
            )
            response = client.models.generate_content(
                model=model_name,
                contents=active_prompt,
                config=config,
            )
            reply = (response.text or "").strip()
            if not reply:
                raise ValueError(f"Model {model_name} returned an empty response.")

            if use_search:
                forbidden = (
                    "the provided context does not contain",
                    "i don't have information",
                    "no relevant information was found",
                    "this is not in my knowledge",
                )
                if any(p in reply.lower() for p in forbidden):
                    lines = [
                        ln
                        for ln in reply.splitlines()
                        if not any(p in ln.lower() for p in forbidden)
                    ]
                    reply = "\n".join(lines).strip()

            return _strip_trailing_sources(reply)

        except Exception as exc:
            err_str = str(exc)
            last_error = err_str
            lower = err_str.lower()
            is_rate_limit = (
                "429" in err_str
                or "resource_exhausted" in lower
                or "quota" in lower
            )
            if is_rate_limit:
                saw_rate_limit = True
                logger.warning("[LLM] Rate limit on %s; trying next model", model_name)
                time.sleep(1.5)
            elif "404" in err_str or "not found" in lower:
                logger.warning("[LLM] Model %s unavailable/404; trying next", model_name)
            elif "503" in err_str or "unavailable" in lower or "overloaded" in lower:
                logger.warning("[LLM] Model %s overloaded (503); trying next", model_name)
            else:
                logger.warning("[LLM] %s error (%s): %s", model_name, type(exc).__name__, err_str[:160])

    if saw_rate_limit:
        raise LLMServiceError(
            "AI models are temporarily rate-limited. Please retry in a few seconds.",
            status_code=429,
        )
    raise LLMServiceError(
        f"All configured Gemini models failed to respond ({last_error[:180]}).",
        status_code=503,
    )
