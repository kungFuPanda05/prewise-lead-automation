# Evaluation

The dataset contains 41 synthetic intake events representing 35 distinct leads. The labels cover six clearly Hot, six clearly Warm, six clearly Cold, five ambiguous, four duplicate or replay, nine safety and five noisy events. The duplicate and opt-out fixtures intentionally share a contact identity with an earlier event. The named businesses, contact details and outbound messages are synthetic.

The same model, extraction schema, scoring rules and routing code run for both prompts. Each run uses a fresh SQLite database at a fixed business date. The runner measures the normal intake path through the CRM and the simulated outbox. It reads the committed record and delivery receipts to score each case.

## Metrics

- Priority accuracy compares all expected and observed Hot, Warm and Cold labels. The confusion matrix counts expected labels in rows, observed labels in columns. First-seen Hot recall excludes repeated identities, so webhook replays and retained opt-out scores cannot inflate it.
- Field accuracy measures the labelled fields in each case. Enumerated fields and contact identifiers use equality. Verbatim spans match a labelled anchor or a documented alternate. Missing labelled facts must stay null. The result is micro-averaged across those checks.
- Routing accuracy requires both the expected route and the expected list of newly sent simulation messages. Duplicate correctness requires the existing lead ID, the expected replay state and zero additional deliveries.
- Latency measures wall-clock intake from a validated fixture to the committed result, including model retries and one pass of the simulator. P95 uses nearest rank. Local inference has zero per-token API charge. Token counts allow rerunning with a specified API rate. Local compute and electricity are outside the API cost metric.

Run `uv run --locked python eval/run.py` to write a JSON result with one record per event and a Markdown summary with the comparison, confusion matrices, per-class metrics and mismatches.

## Local Qwen prompt comparison

The model was Qwen3-4B-Instruct-2507, Xylolabs Q4_K_M GGUF, running on Apple M5 with Metal and llama.cpp build b13413. Both prompts used the same code, schema and synthetic inputs with greedy decoding and one inference slot. The raw results include prompt and dataset hashes, per-case validation and latency, decision signals and simulated messages. [Structured results](../eval/results.json)

| Prompt | Score accuracy | First-seen Hot recall | Field accuracy | Routing correctness | Duplicate handling | Median / P95 intake | API cost per lead |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| v1 | 97.6% | 100.0% | 114/121 (94.2%) | 37/41 (90.2%) | 4/4 | 2.58 s / 3.64 s | $0.00 |
| v2 | 100.0% | 100.0% | 117/121 (96.7%) | 40/41 (97.6%) | 4/4 | 2.98 s / 4.38 s | $0.00 |

Both runs stored 35 leads and validated all 31 model calls. v1 used 7,089 input and 3,765 output tokens. v2 used 18,714 input and 3,130 output tokens. v2 is the default because the improved intent extraction caught terse buying requests and reduced unnecessary handovers. v2 took 0.40 seconds longer at the median in this run.

### Confusion matrices and per-class metrics

**v1**

| Expected class | Predicted Hot | Predicted Warm | Predicted Cold | Precision | Recall |
| --- | ---: | ---: | ---: | ---: | ---: |
| Hot | 13 | 0 | 0 | 100.0% | 100.0% |
| Warm | 0 | 11 | 1 | 100.0% | 91.7% |
| Cold | 0 | 0 | 16 | 94.1% | 100.0% |

**v2**

| Expected class | Predicted Hot | Predicted Warm | Predicted Cold | Precision | Recall |
| --- | ---: | ---: | ---: | ---: | ---: |
| Hot | 13 | 0 | 0 | 100.0% | 100.0% |
| Warm | 0 | 12 | 0 | 100.0% | 100.0% |
| Cold | 0 | 0 | 16 | 100.0% | 100.0% |

### Extraction by field

| Field | v1 correct / labelled | v2 correct / labelled |
| --- | ---: | ---: |
| budget | 21/21 | 21/21 |
| company | 4/4 | 4/4 |
| decision maker | 7/7 | 7/7 |
| email | 4/4 | 4/4 |
| intent | 23/28 | 27/28 |
| location | 3/3 | 3/3 |
| need | 2/2 | 2/2 |
| phone | 3/3 | 3/3 |
| service | 29/30 | 28/30 |
| timeline | 18/19 | 18/19 |

## Remaining errors

- **v1, n02.** The long reporting enquiry was classified as noncommercial and its timing was missed. The workflow parked it as Cold. v2 recovered the commercial intent and the deferred schedule, and asked about budget.
- **v1, a03.** The terse inquiry expressed an intent to hire without naming a service. v1 labelled the intent unclear and held it for review. v2 recognized enough purchase intent to ask one clarification with up to two questions.
- **v1, c02 and c06.** The opt-out guesses triggered human review for a spam pitch and a phone-repair request. v2 parked both without outreach.
- **v2, c04.** The model returned an unknown service for an explicit civil-engineering request. The lead stayed Cold and received an unnecessary clarification. This is the single routing mismatch in v2. Add less common out-of-catalog requests to the shadow-pilot review set.

## What changed after the first live run

The first live run used the same two prompts and model at commit `c6def28`. Each prompt caught four of nine first-seen Hot leads. The main errors were lost grounding evidence. In h02 and h04, v2 named the correct service but its proposed need span omitted the service cue. The Warm demo named automation and quoted only “quote.” For these cases the workflow now searches the buyer's request for a verbatim phrase with the catalog cue. When the model's category has no matching evidence, recovery requires a single supported catalog category.

In h03 and h05 the budget was present in the message as an amount or an approval, and the model omitted or shortened the relevant span. The workflow now accepts a single amount with explicit buyer funding context, or a clear statement of approval, and preserves nearby uncertainty. A quoted competitor price does not count as the buyer's budget. In c02 and c06, the baseline prompt suggested opt-out without an explicit stop request. These suggestions now hold outreach for review. Direct opt-out language still suppresses the identity immediately.

These cases informed the changes. The final run is a repeatable regression benchmark on this synthetic dataset. Performance on actual enquiry streams requires a shadow pilot with fresh human labels.

## Gemini 3.1 Flash-Lite prompt comparison

The live Google Gemini API processed the same 41 events with the same schema, business clock and scoring code. Each prompt stored 35 leads and achieved 100% first-seen Hot recall. The [raw results](../eval/gemini-results.json) include per-event traces and usage.

| Prompt | Correct score | Correct route and messages | Labelled fields | Duplicate handling | Median / P95 intake | Estimated API cost per lead |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| v1 | 41/41 | 40/41 | 115/121 | 4/4 | 3.91 s / 8.01 s | $0.000190 |
| v2 | 41/41 | 41/41 | 120/121 | 4/4 | 4.04 s / 7.18 s | $0.000287 |

The Gemini benchmark spaced request starts at least 4.5 seconds apart. Its intake times include any wait imposed by that pacing and any retries. The cost uses standard text rates of $0.25 per million input tokens and $1.50 per million output tokens, including thinking. [Gemini API pricing](https://aistudio.google.com/docs/pricing#gemini-3.1-flash-lite)

v1 sent a generic follow-up in w04, where a budget clarification was expected. v2 sent the expected clarification after two timeouts and a successful retry. The one remaining v2 field mismatch had no impact on the expected route. v2 remains the default for both providers.

## Executed demo

The demo used the selected prompt and the same local model as the benchmark.

| Case | End state | Recorded action |
| --- | --- | --- |
| Hot | Booked | Offered slots, accepted `BOOK 1` and recorded a sandbox Google Meet confirmation |
| Warm | Awaiting reply | Sent one clarification covering budget and timing |
| Cold | Parked | Stored the noncommercial enquiry without an outbound message |
| Adversarial | Handed over | Held outreach and surfaced the suspected instruction attempt in the review queue |

A separate smoke run sent an unseen enquiry through the live website endpoint and accepted its booking reply through Instagram using the same email. It verified a single CRM record, a single booking and confirmation, idempotent replay, HTTP 409 for a changed payload with the same event ID, and suppression after an opt-out. The automated suite also covers repair, timeout fallback, failed CRM writes, retry exhaustion, state transitions and concurrent intake.

The same four demo scenarios also ran with live Gemini. The Hot enquiry booked, the Warm case awaited a reply, the Cold case parked and the adversarial case went to review. The input guardrail handled the adversarial case before inference.
