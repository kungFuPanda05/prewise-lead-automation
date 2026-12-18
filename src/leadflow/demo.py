from __future__ import annotations

import json
from pathlib import Path

from .schema import normalize
from .workflow import Workflow

SCENARIOS = json.loads(Path(__file__).with_suffix(".json").read_text(encoding="utf-8"))


def run_scenario(flow: Workflow, label: str) -> dict:
    case = SCENARIOS[label]
    result = flow.ingest(normalize(case["source"], case["payload"]))
    record = flow.inspect(result["lead_id"])
    outcome = {"intake": result, "crm": record}
    if label == "hot" and record["status"] == "booking_offered":
        reply = normalize("website", {
            "submission_id": "demo-hot-book",
            "contact": case["payload"]["contact"],
            "enquiry": "BOOK 1",
        })
        outcome["booking_reply"] = flow.ingest(reply)
        outcome["after_booking"] = flow.inspect(result["lead_id"])
    return outcome
