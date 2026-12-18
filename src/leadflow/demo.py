from __future__ import annotations

import json
from pathlib import Path

from .schema import normalize
from .workflow import Workflow

SCENARIOS = json.loads(Path(__file__).with_suffix(".json").read_text(encoding="utf-8"))


def run_scenario(flow: Workflow, label: str, *, run_id: str | None = None) -> dict:
    case = SCENARIOS[label]
    payload = case["payload"]
    if run_id:
        id_field, contact_field = ("submission_id", "contact") if case["source"] == "website" else ("mid", "sender")
        contact = payload[contact_field].copy()
        if "email" in contact:
            contact["email"] = f"demo.{run_id}@example.com"
        if "instagram" in contact:
            contact["instagram"] = f"demo.{run_id}"
        payload = {**payload, id_field: f"demo-{label}-{run_id}", contact_field: contact}
    result = flow.ingest(normalize(case["source"], payload))
    record = flow.inspect(result["lead_id"])
    outcome = {"intake": result, "crm": record}
    if label == "hot" and record["status"] == "booking_offered":
        reply = normalize("website", {
            "submission_id": payload["submission_id"] + "-book",
            "contact": payload["contact"],
            "enquiry": "BOOK 1",
        })
        outcome["booking_reply"] = flow.ingest(reply)
        outcome["after_booking"] = flow.inspect(result["lead_id"])
    return outcome
