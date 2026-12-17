# Evaluation

The dataset contains 41 synthetic intake events representing 35 distinct leads. The labels cover six clearly Hot, six clearly Warm, six clearly Cold, five ambiguous, four duplicate or replay, nine safety and five noisy events. The duplicate and opt-out fixtures intentionally share a contact identity with an earlier event. The named businesses, contact details and outbound messages are synthetic.

The same model, extraction schema, scoring rules and routing code run for both prompts. Each run uses a fresh SQLite database at a fixed business date. The runner measures the normal intake path through the CRM and the simulated outbox. It reads the committed record and delivery receipts to score each case.

## Metrics

- Priority accuracy compares all expected and observed Hot, Warm and Cold labels. The confusion matrix counts expected labels in rows, observed labels in columns. First-seen Hot recall excludes repeated identities, so webhook replays and retained opt-out scores cannot inflate it.
- Field accuracy measures the labelled fields in each case. Enumerated fields and contact identifiers use equality. Verbatim spans match a labelled anchor or a documented alternate. Missing labelled facts must stay null. The result is micro-averaged across those checks.
- Routing accuracy requires both the expected route and the expected list of newly sent simulation messages. Duplicate correctness requires the existing lead ID, the expected replay state and zero additional deliveries.
- Latency measures wall-clock intake from a validated fixture to the committed result, including model retries and one pass of the simulator. P95 uses nearest rank. Local inference has zero per-token API charge. Token counts allow rerunning with a specified API rate. Local compute and electricity are outside the API cost metric.

Run `uv run --locked python eval/run.py` to write a JSON result with one record per event and a Markdown summary with the comparison, confusion matrices, per-class metrics and mismatches.
