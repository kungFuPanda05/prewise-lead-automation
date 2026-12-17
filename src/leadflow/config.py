import os

from .extractor import ChatModel, Extractor
from .store import Store
from .workflow import Workflow


def build_workflow(db=None, version=None) -> Workflow:
    model = ChatModel(
        url=os.getenv("LEAD_MODEL_URL", "http://127.0.0.1:8089/v1"),
        name=os.getenv("LEAD_MODEL", "Qwen3-4B-Instruct-2507-Q4_K_M"),
        key=os.getenv("LEAD_MODEL_KEY"),
        timeout=float(os.getenv("LEAD_MODEL_TIMEOUT", "30")),
    )
    return Workflow(
        Store(db or os.getenv("LEAD_DB", "var/leads.sqlite3")),
        Extractor(model, version or os.getenv("LEAD_PROMPT", "v2")),
    )
