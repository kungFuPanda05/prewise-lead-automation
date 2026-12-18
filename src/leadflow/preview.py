from __future__ import annotations

import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse

from .api import create_app
from .blob_store import BlobStore
from .config import build_workflow
from .demo import SCENARIOS, run_scenario
from .extractor import Completion, Extractor, ModelFailure
from .schema import utc_now
from .store import CRMUnavailable, Store, digest, to_json
from .workflow import Workflow

LIVE_NOTICE = "Gemini qualifies eligible enquiries and the hosted SQLite CRM saves each case. Bookings and messages are simulated."
REPLAY_NOTICE = "Each run uses recorded Qwen qualification output and a fresh SQLite database. Bookings and messages are simulated."


class RecordedModel:
    def __init__(self, recording: dict):
        self.name = recording["model"] + " (recorded)"
        self.completions = recording["completions"]

    def complete(self, messages: list[dict], schema: dict) -> Completion:
        response = self.completions.get(digest(to_json(messages)))
        if response is None:
            raise ModelFailure("unrecorded_demo_prompt")
        return Completion(**response)


def take_public_run(store: Store, maximum: int) -> bool:
    # The persistent database makes the public Gemini allowance atomic across requests.
    day = utc_now().date().isoformat()

    def reserve(conn):
        row = conn.execute(
            "INSERT INTO hosted_demo_budget(day, used) VALUES (?, 1) "
            "ON CONFLICT(day) DO UPDATE SET used = used + 1 WHERE used < ? RETURNING used",
            (day, maximum),
        ).fetchone()
        return row is not None

    return store.run(reserve, write=True)


def create_preview() -> FastAPI:
    directory = Path(__file__).parent
    page = (directory / "preview.html").read_text(encoding="utf-8")
    app = FastAPI(title="Prewise lead automation demo")
    live = os.getenv("LEAD_HOSTED_LIVE") == "1"
    if live:
        if not os.getenv("GEMINI_API_KEY") or os.getenv("LEAD_MODEL_URL"):
            raise RuntimeError("The live hosted mode requires a Gemini API key and the default Gemini URL")
        key = os.environ["LEAD_ACCESS_KEY"]
        if not key:
            raise RuntimeError("The live hosted mode needs a webhook access key")
        blob_token = os.getenv("BLOB_READ_WRITE_TOKEN")
        if blob_token:
            flow = build_workflow(store=BlobStore(blob_token))
        else:
            db = Path(os.environ["LEAD_DB"])
            if not db.is_absolute() or os.getenv("VERCEL") == "1":
                raise RuntimeError("The live hosted mode needs a private Blob store or a mounted SQLite volume")
            flow = build_workflow(db)
        maximum = int(os.getenv("LEAD_DEMO_DAILY_LIMIT", "12"))
        if maximum <= 0:
            raise RuntimeError("LEAD_DEMO_DAILY_LIMIT must be positive")
        app.mount("/api", create_app(flow, access_key=key))
        page = page.replace("{{API_LINK}}", ' · <a href="./api/docs">Live webhook API</a>')
    else:
        recording = json.loads((directory / "demo-completions.json").read_text(encoding="utf-8"))
        page = page.replace("{{API_LINK}}", "")

    page = page.replace("{{MODEL_MODE}}", "live" if live else "recorded")
    page = page.replace("{{NOTICE}}", LIVE_NOTICE if live else REPLAY_NOTICE)

    @app.exception_handler(CRMUnavailable)
    async def crm_retry(request: Request, error: CRMUnavailable):
        return JSONResponse(status_code=503, content={"detail": "CRM unavailable. Try again shortly."},
                            headers={"Retry-After": "3"})

    @app.get("/", response_class=HTMLResponse)
    def home():
        return page

    @app.get("/health")
    def health():
        if live:
            flow.store.run(lambda conn: conn.execute("SELECT 1").fetchone())
            return {"crm": "persistent SQLite", "qualification": "live Gemini", "model": flow.extractor.model.name,
                    "delivery": "simulation"}
        return {"crm": "isolated SQLite", "qualification": "recorded Qwen responses", "delivery": "simulation"}

    @app.post("/demo/{scenario}")
    def process(scenario: str):
        if scenario not in SCENARIOS:
            raise HTTPException(404, "Unknown demo case")
        if live:
            if not take_public_run(flow.store, maximum):
                raise HTTPException(429, "The public demo has reached its daily run limit")
            return run_scenario(flow, scenario, run_id=uuid4().hex[:16])
        with TemporaryDirectory(prefix="lead-preview-") as temp:
            model = RecordedModel(recording)
            recorded_flow = Workflow(Store(Path(temp) / "leads.sqlite3"), Extractor(model, recording["prompt"]))
            return run_scenario(recorded_flow, scenario)

    return app
