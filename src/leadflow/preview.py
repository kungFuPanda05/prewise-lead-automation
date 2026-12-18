from __future__ import annotations

import json
from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse

from .demo import SCENARIOS, run_scenario
from .extractor import Completion, Extractor, ModelFailure
from .store import Store, digest, to_json
from .workflow import Workflow


class RecordedModel:
    def __init__(self, recording: dict):
        self.name = recording["model"] + " (recorded)"
        self.completions = recording["completions"]

    def complete(self, messages: list[dict], schema: dict) -> Completion:
        response = self.completions.get(digest(to_json(messages)))
        if response is None:
            raise ModelFailure("unrecorded_demo_prompt")
        return Completion(**response)


def create_preview() -> FastAPI:
    directory = Path(__file__).parent
    page = (directory / "preview.html").read_text(encoding="utf-8")
    recording = json.loads((directory / "demo-completions.json").read_text(encoding="utf-8"))
    app = FastAPI(title="Prewise lead automation demo")

    @app.get("/", response_class=HTMLResponse)
    def home():
        return page

    @app.get("/health")
    def health():
        return {"crm": "isolated SQLite", "qualification": "recorded Qwen responses", "delivery": "simulation"}

    @app.post("/demo/{scenario}")
    def process(scenario: str):
        if scenario not in SCENARIOS:
            raise HTTPException(404, "Unknown demo case")
        with TemporaryDirectory(prefix="lead-preview-") as temp:
            model = RecordedModel(recording)
            flow = Workflow(Store(Path(temp) / "leads.sqlite3"), Extractor(model, recording["prompt"]))
            return run_scenario(flow, scenario)

    return app
