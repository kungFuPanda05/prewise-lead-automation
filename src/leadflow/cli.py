from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from pydantic import ValidationError

from .config import build_workflow
from .schema import normalize
from .store import CRMUnavailable, EventConflict


def print_json(result) -> None:
    print(json.dumps(result, indent=2, ensure_ascii=False))


def demo(db: str | None, variant: str | None) -> dict:
    dataset = json.loads(Path(__file__).with_name("demo.json").read_text(encoding="utf-8"))

    def run(path):
        flow = build_workflow(path, version=variant)
        scenarios = {}
        for label, case in dataset.items():
            event = normalize(case["source"], case["payload"])
            result = flow.ingest(event)
            snapshot = flow.inspect(result["lead_id"])
            entry = {"intake": result, "crm": snapshot}
            if label == "hot" and snapshot["status"] == "booking_offered":
                reply = normalize("website", {
                    "submission_id": "demo-hot-book",
                    "contact": case["payload"]["contact"],
                    "enquiry": "BOOK 1",
                })
                entry["booking_reply"] = flow.ingest(reply)
                entry["after_booking"] = flow.inspect(result["lead_id"])
            scenarios[label] = entry
        return scenarios

    if db:
        return run(db)
    with TemporaryDirectory(prefix="leadflow-demo-") as directory:
        return run(Path(directory) / "demo.sqlite3")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Lead automation sandbox")
    parser.add_argument("--db", help="SQLite path, otherwise LEAD_DB or var/leads.sqlite3")
    parser.add_argument("--prompt", choices=["v1", "v2"])
    commands = parser.add_subparsers(dest="command", required=True)
    serve = commands.add_parser("serve", help="Serve the webhook and local CRM API on loopback")
    serve.add_argument("--port", type=int, default=8090)
    ingest = commands.add_parser("ingest", help="Process a payload through the same workflow as the webhook")
    ingest.add_argument("source", choices=["website", "instagram"])
    ingest.add_argument("file", type=Path)
    view = commands.add_parser("inspect", help="Show one lead, its activity and simulated messages")
    view.add_argument("lead_id")
    commands.add_parser("review", help="List leads awaiting a sales handover")
    commands.add_parser("errors", help="Inspect the error queue and CRM retry spool")
    commands.add_parser("tick", help="Retry due deliveries and expire stale clarifications")
    commands.add_parser("demo", help="Run four sample scenarios and simulate the Hot lead booking")
    args = parser.parse_args(argv)

    try:
        if args.command == "demo":
            result = demo(args.db, args.prompt)
            print_json(result)
            expected = {"hot": ("Hot", "booking_offer"), "warm": ("Warm", "clarification"),
                        "cold": ("Cold", "park"), "adversarial": ("Cold", "human_review")}
            for label, (score, route) in expected.items():
                receipt = result[label]["intake"]
                if receipt["decision"]["score"] != score or receipt["route"] != route:
                    return 1
            return 0 if result["hot"].get("after_booking", {}).get("status") == "booked" else 1

        flow = build_workflow(args.db, args.prompt)
        if args.command == "serve":
            from uvicorn import run

            from .api import create_app

            run(create_app(flow), host="127.0.0.1", port=args.port)
            return 0
        if args.command == "ingest":
            payload = json.loads(args.file.read_text(encoding="utf-8"))
            print_json(flow.ingest(normalize(args.source, payload)))
        elif args.command == "inspect":
            result = flow.inspect(args.lead_id)
            if result is None:
                parser.error("lead ID not found")
            print_json(result)
        elif args.command == "review":
            print_json(flow.review_queue())
        elif args.command == "errors":
            print_json(flow.errors())
        elif args.command == "tick":
            print_json(flow.tick())
        return 0
    except ValidationError as error:
        print_json([{"loc": list(item["loc"]), "type": item["type"]} for item in error.errors()])
    except (OSError, ValueError, CRMUnavailable, EventConflict) as error:
        print(str(error), file=sys.stderr)
    return 1
