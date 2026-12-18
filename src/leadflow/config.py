import os

from .extractor import ChatModel, Extractor, GeminiModel, Model
from .store import Store
from .workflow import Workflow

GEMINI_MODEL = "gemini-3.1-flash-lite"


def build_model() -> Model:
    url = os.getenv("LEAD_MODEL_URL")
    gemini_key = os.getenv("GEMINI_API_KEY")
    timeout = float(os.getenv("LEAD_MODEL_TIMEOUT", "30"))
    if gemini_key and not url:
        return GeminiModel(os.getenv("LEAD_MODEL", GEMINI_MODEL), gemini_key, timeout)
    return ChatModel(
        url or "http://127.0.0.1:8089/v1",
        os.getenv("LEAD_MODEL", "Qwen3-4B-Instruct-2507-Q4_K_M"),
        os.getenv("LEAD_MODEL_KEY"),
        timeout,
    )


def build_workflow(db=None, version=None, *, store: Store | None = None) -> Workflow:
    return Workflow(
        store if store is not None else Store(db or os.getenv("LEAD_DB", "var/leads.sqlite3")),
        Extractor(build_model(), version or os.getenv("LEAD_PROMPT", "v2")),
    )
