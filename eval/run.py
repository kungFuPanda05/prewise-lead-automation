"""Run the full workflow on a fresh CRM per prompt and retain per-case evidence."""

from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime
import json
import math
import os
import platform
from pathlib import Path
import statistics
from tempfile import TemporaryDirectory
from time import perf_counter
import unicodedata

from leadflow.config import build_workflow
from leadflow.schema import normalize
from leadflow.store import digest

ROOT = Path(__file__).resolve().parent
LABELS = ["Hot", "Warm", "Cold"]
EVAL_TIME = datetime.fromisoformat("2026-12-17T11:00:00+00:00")
CATEGORICAL = {"service", "intent", "email", "phone"}


def match_field(name, expected, observed) -> bool:
    if isinstance(expected, dict):
        return any(match_field(name, value, observed) for value in expected["any"])
    if expected is None or observed is None:
        return expected == observed
    actual = " ".join(unicodedata.normalize("NFKC", observed).casefold().split())
    wanted = " ".join(unicodedata.normalize("NFKC", expected).casefold().split())
    return wanted == actual if name in CATEGORICAL else wanted in actual


def outcomes(rows):
    matrix = {expected: dict.fromkeys(LABELS, 0) for expected in LABELS}
    for row in rows:
        matrix[row["expected_score"]][row["score"]] += 1
    metrics = {}
    for label in LABELS:
        tp = matrix[label][label]
        support = sum(matrix[label].values())
        predicted = sum(matrix[expected][label] for expected in LABELS)
        metrics[label] = {
            "precision": tp / predicted if predicted else None,
            "recall": tp / support if support else None,
            "support": support,
        }
    return {
        "accuracy": sum(matrix[label][label] for label in LABELS) / len(rows),
        "matrix": matrix, "per_class": metrics,
    }


def field_metrics(rows):
    keys = sorted({key for row in rows for key in row["fields"]})
    counts = {key: {"correct": 0, "total": 0} for key in keys}
    for row in rows:
        for name, result in row["fields"].items():
            counts[name]["total"] += 1
            counts[name]["correct"] += result["pass"]
    total = sum(item["total"] for item in counts.values())
    correct = sum(item["correct"] for item in counts.values())
    return {"micro_accuracy": correct / total, "correct": correct, "total": total, "per_field": counts}


def benchmark(cases, variant, db, input_price, output_price, on_row):
    flow = build_workflow(db, version=variant)
    flow.clock = lambda: EVAL_TIME
    rows = []
    groups = {}
    for index, case in enumerate(cases, 1):
        expected = case["expected"]
        group = case["group"]
        first_seen = group not in groups
        start = perf_counter()
        receipt = flow.ingest(normalize(case["source"], case["payload"]))
        latency = perf_counter() - start
        lead_id = receipt["lead_id"]
        identity_ok = (lead_id not in groups.values()) if first_seen else (lead_id == groups[group])
        groups.setdefault(group, lead_id)
        snapshot = flow.inspect(lead_id)
        actual = snapshot["qualification"] | flow.store.run(lambda conn: json.loads(conn.execute(
            "SELECT contact FROM leads WHERE id=?", (lead_id,)
        ).fetchone()[0]))
        delivered = {row["id"]: row["kind"] for row in snapshot["outbox"] if row["status"] == "sent"}
        previous = {outbox_id for prior in rows for outbox_id in prior["outbox_ids"]}
        sent_now = [kind for outbox_id, kind in delivered.items() if outbox_id not in previous]
        routes_ok = receipt["route"] == expected["route"] and sent_now == expected["sent_now"]
        fields = {name: {
            "expected": label, "actual": actual.get(name), "pass": match_field(name, label, actual.get(name)),
        } for name, label in expected["fields"].items()}
        attempts = receipt["attempts"] if not receipt["replayed"] else []
        row = {
            "id": case["id"], "category": case["category"], "first_seen": first_seen,
            "expected_score": expected["score"], "score": receipt["decision"]["score"],
            "decision": receipt["decision"], "expected_route": expected["route"], "route": receipt["route"],
            "expected_sent": expected["sent_now"], "sent_now": sent_now, "route_ok": routes_ok,
            "replay_ok": receipt["replayed"] == expected["replay"], "identity_ok": identity_ok,
            "duplicate_ok": None if case["category"] != "duplicate" else (
                identity_ok and receipt["replayed"] == expected["replay"] and not sent_now),
            "lead_status": snapshot["status"], "outbox_ids": sorted(delivered),
            "latency_ms": round(latency * 1000, 3), "fields": fields, "model_attempts": attempts,
            "input_tokens": sum(attempt.get("input_tokens", 0) for attempt in attempts),
            "output_tokens": sum(attempt.get("output_tokens", 0) for attempt in attempts),
        }
        rows.append(row)
        on_row(index, row)

    latency = sorted(row["latency_ms"] for row in rows)
    inference_rows = [row for row in rows if row["model_attempts"]]
    input_tokens = sum(row["input_tokens"] for row in rows)
    output_tokens = sum(row["output_tokens"] for row in rows)
    total_cost = (input_price * input_tokens + output_price * output_tokens) / 1_000_000
    duplicate_rows = [row for row in rows if row["duplicate_ok"] is not None]
    return {
        "prompt": variant, "model": flow.extractor.model.name,
        "prompt_sha256": digest(flow.extractor.prompt),
        "schema_sha256": digest(json.dumps(flow.extractor.schema, sort_keys=True)),
        "summary": {
            "events": len(rows), "unique_leads_expected": len(groups),
            "unique_leads_stored": flow.store.run(lambda conn: conn.execute("SELECT count(*) FROM leads").fetchone()[0]),
            "classification": outcomes(rows), "first_seen_classification": outcomes([r for r in rows if r["first_seen"]]),
            "route_accuracy": sum(row["route_ok"] for row in rows) / len(rows),
            "duplicates": {"correct": sum(row["duplicate_ok"] for row in duplicate_rows), "total": len(duplicate_rows)},
            "field_accuracy": field_metrics(rows),
            "latency_ms": {
                "mean": round(statistics.mean(latency), 2), "median": round(statistics.median(latency), 2),
                "p95": round(latency[math.ceil(.95 * len(latency)) - 1], 2),
                "median_with_inference": round(statistics.median(r["latency_ms"] for r in inference_rows), 2)
                if inference_rows else None,
            },
            "model_calls": sum(len(row["model_attempts"]) for row in rows),
            "valid_calls": sum(a["outcome"] == "valid" for row in rows for a in row["model_attempts"]),
            "input_tokens": input_tokens, "output_tokens": output_tokens,
            "cost_usd": total_cost, "cost_usd_per_event": total_cost / len(rows),
            "cost_usd_per_unique_lead": total_cost / len(groups),
        },
        "cases": rows,
    }


def pct(value):
    return "—" if value is None else f"{value:.1%}"


def render(blob):
    lines = ["# Evaluation run", "",
             f"{blob['model']} on {blob['platform']}. {blob['cases']} synthetic events across "
             f"{blob['groups']} expected lead identities.", "",
             "| Prompt | Score accuracy | Hot recall | Field accuracy | Routing | Dedupe | Median / P95 ms | API $ / lead |",
             "|---|---:|---:|---:|---:|---:|---:|---:|"]
    for run in blob["runs"]:
        s = run["summary"]
        c = s["classification"]
        d = s["duplicates"]
        lat = s["latency_ms"]
        lines.append(f"| {run['prompt']} | {pct(c['accuracy'])} | {pct(c['per_class']['Hot']['recall'])} | "
                     f"{pct(s['field_accuracy']['micro_accuracy'])} | {pct(s['route_accuracy'])} | "
                     f"{d['correct']}/{d['total']} | {lat['median']:.0f} / {lat['p95']:.0f} | "
                     f"${s['cost_usd_per_unique_lead']:.6f} |")
    for run in blob["runs"]:
        s = run["summary"]
        classification = s["classification"]
        lines.extend(["", f"## {run['prompt']}", "",
                      "| Actual \\ predicted | Hot | Warm | Cold | Precision | Recall |",
                      "|---|---:|---:|---:|---:|---:|"])
        for label, counts in classification["matrix"].items():
            p = classification["per_class"][label]
            lines.append(f"| {label} | {counts['Hot']} | {counts['Warm']} | {counts['Cold']} | "
                         f"{pct(p['precision'])} | {pct(p['recall'])} |")
        first_seen = s["first_seen_classification"]["per_class"]["Hot"]
        lines.extend(["", f"First-seen Hot recall {pct(first_seen['recall'])} on {first_seen['support']} Hot leads. "
                      f"{s['unique_leads_stored']} leads stored. {s['valid_calls']}/{s['model_calls']} model calls "
                      f"passed validation. {s['input_tokens']:,} input and {s['output_tokens']:,} output tokens.",
                      "", "| Field | Correct / labelled |", "|---|---:|"])
        for name, field_result in s["field_accuracy"]["per_field"].items():
            lines.append(f"| {name} | {field_result['correct']}/{field_result['total']} |")
        lines.extend(["", "### Score or routing errors", ""])
        failures = [row for row in run["cases"] if
                    row["score"] != row["expected_score"] or not row["route_ok"] or not row["identity_ok"]]
        if not failures:
            lines.append("None on this dataset.")
        for row in failures:
            missed = [key for key, value in row["fields"].items() if not value["pass"]]
            lines.append(f"- **{row['id']}** expected {row['expected_score']} / {row['expected_route']}. "
                         f"Observed {row['score']} / {row['route']}. Expected messages "
                         f"{row['expected_sent'] or 'none'}, observed {row['sent_now'] or 'none'}. "
                         f"Field misses {', '.join(missed) or 'none'}.")
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, default=ROOT / "leads.jsonl")
    parser.add_argument("--out", type=Path, default=ROOT / "local")
    parser.add_argument("--prompt", action="append", choices=["v1", "v2"])
    parser.add_argument("--input-usd-per-million", type=float, default=0)
    parser.add_argument("--output-usd-per-million", type=float, default=0)
    args = parser.parse_args()
    if args.input_usd_per_million < 0 or args.output_usd_per_million < 0:
        parser.error("token prices must be nonnegative")
    raw = args.dataset.read_text(encoding="utf-8")
    cases = [json.loads(line) for line in raw.splitlines() if line.strip()]
    if not cases:
        parser.error("dataset is empty")
    args.out.mkdir(parents=True, exist_ok=True)
    runs = []
    with TemporaryDirectory(prefix="leadflow-eval-") as tmp:
        for variant in dict.fromkeys(args.prompt or ["v1", "v2"]):
            def progress(index, row, variant=variant):
                print(f"{variant} {index:02d}/{len(cases)} {row['id']} {row['score']}/{row['route']} "
                      f"({row['latency_ms']:.0f} ms)", flush=True)
            runs.append(benchmark(cases, variant, Path(tmp) / f"{variant}.sqlite3",
                                  args.input_usd_per_million, args.output_usd_per_million, progress))
    blob = {
        "model": runs[0]["model"],
        "runtime_build": os.getenv("LEAD_EVAL_RUNTIME", "not supplied"),
        "platform": f"{platform.system()} {platform.machine()} (Python {platform.python_version()})",
        "dataset_sha256": digest(raw),
        "cases": len(cases), "groups": len({case["group"] for case in cases}),
        "categories": dict(Counter(case["category"] for case in cases)),
        "eval_clock": EVAL_TIME.isoformat(),
        "usd_per_million": {"input": args.input_usd_per_million, "output": args.output_usd_per_million},
        "runs": runs,
    }
    (args.out / "results.json").write_text(json.dumps(blob, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    (args.out / "report.md").write_text(render(blob), encoding="utf-8")
    if any(run["summary"]["valid_calls"] == 0 for run in runs):
        parser.exit(2, "Run recorded no valid model calls for at least one prompt. Check the provider.\n")


if __name__ == "__main__":
    main()
