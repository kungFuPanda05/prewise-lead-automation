# Lead automation for a technology services team

This Prewise Digital take-home turns an Instagram enquiry or website form into a scored lead, a simulated follow-up, or a sales handover. Qwen or Gemini extracts quotes from the enquiry. Python validates those quotes, applies the scoring rubric and controls every state change. SQLite holds the CRM, event receipts, activity history, outbox, demo calendar and error queue.

## Run locally

Install Python 3.11 or later and [uv](https://docs.astral.sh/uv/getting-started/installation/).

```bash
uv sync --locked
uv run --locked python -m unittest discover -s tests -v
```

To use Google Gemini, copy `.env.example` to `.env`, set `GEMINI_API_KEY` there and source the file with `set -a; . ./.env; set +a`. This selects `gemini-3.1-flash-lite` on Google's Gemini API. Leave the model URL commented to use Gemini's native endpoint.

To use local Qwen, install [llama.cpp](https://github.com/ggml-org/llama.cpp/releases) and run the model server in a separate terminal. The first run downloads the quantized model, about 2.5 GB. Use `-m /path/to/model.gguf` in place of `-hf …` to reuse a downloaded copy.

```bash
llama-server -hf Xylolabs/Qwen3-4B-Instruct-2507-GGUF:Q4_K_M \
  --alias Qwen3-4B-Instruct-2507-Q4_K_M --host 127.0.0.1 --port 8089 \
  --ctx-size 4096 --parallel 1
```

For another compatible chat-completions endpoint, export `LEAD_MODEL_URL` with `/v1`, `LEAD_MODEL` and an optional `LEAD_MODEL_KEY`. The default prompt is `v2`.

Run the four scenarios in a fresh temporary CRM. The Hot example includes the lead's `BOOK 1` reply and a simulated Google Meet reservation. Add `--db var/demo.sqlite3` before `demo` to retain the sample CRM.

```bash
uv run --locked leadctl demo
```

For webhook testing, start `uv run --locked leadctl serve` and open [interactive API docs](http://127.0.0.1:8090/docs). The API and CLI both use `var/leads.sqlite3` by default.

```bash
curl -sS http://127.0.0.1:8090/webhooks/website \
  -H 'Content-Type: application/json' \
  -d '{"submission_id":"website-001","contact":{"email":"lead@example.com"},"enquiry":"I want a sales analytics dashboard. Budget USD 5000. Launch in 3 months."}'

curl -sS http://127.0.0.1:8090/webhooks/instagram \
  -H 'Content-Type: application/json' \
  -d '{"mid":"dm-001","kind":"dm","sender":{"instagram":"paper.fern.demo"},"text":"Can you quote for an enquiry workflow automation?"}'
```

Use `leadctl inspect LEAD_ID` for a lead's status, outbound copy, calendar and activity, `leadctl review` for the sales queue and `leadctl errors` for failed stages. Run `leadctl tick` to process due retries and expire unanswered clarifications. Schedule `tick` every minute for an ongoing sandbox. `POST /worker/tick` runs the same operation through the API.

## Hosted demo

[Open the live hosted demo](https://prewise-lead-automation-mu.vercel.app).

The public demo runs the four synthetic cases on Vercel. Gemini 3.1 Flash-Lite qualifies eligible enquiries, and a private Vercel Blob store keeps the SQLite CRM across requests and deployments. Open a case to see its score, simulated delivery and activity history. The [deployment health endpoint](https://prewise-lead-automation-mu.vercel.app/health) identifies the active model and CRM mode.

`uv run --locked uvicorn app:app --host 127.0.0.1 --port 8091` runs the recorded demo locally when live mode is unset.

### Deploy live Gemini

Set `LEAD_HOSTED_LIVE=1` and configure `GEMINI_API_KEY` and `LEAD_ACCESS_KEY` as server-side secrets. Vercel needs a connected private Blob store with `BLOB_READ_WRITE_TOKEN`. The app stores a SQLite snapshot there and uses conditional writes to keep concurrent updates consistent. On a container host, mount a persistent volume and set `LEAD_DB` to an absolute file path on that volume. The Dockerfile starts the app on the host's `PORT`.

The public demo has 12 synthetic runs per UTC day by default. Set `LEAD_DEMO_DAILY_LIMIT` to adjust that allowance. The API docs are at `/api/docs`. Authorize requests using `LEAD_ACCESS_KEY` in the `X-Lead-Access-Key` header. The API accepts synthetic website and Instagram payloads and lets you inspect the persisted CRM, review queue and worker. Outbound messages and calendar reservations are simulated.

## Design decisions

- **Python, Pydantic and FastAPI.** The same workflow runs through sample replays, the CLI and HTTP. Pydantic validates both payload types and every LLM completion. An invalid completion receives a repair instruction on retry. After three failed attempts, the record goes to sales with a low-confidence fallback and an error ticket.
- **Qwen through llama.cpp or Gemini through Google's Gemini API.** Structured decoding and a second validator make the extraction contract explicit. The model reads only the prepared enquiry. Facts that affect priority need an exact quote. The workflow can recover a catalog phrase from the same buyer request when the model returns a generic span such as “quote.” Code checks budget, urgency, service fit and permission to contact.
- **SQLite as the CRM.** One file makes the workflow easy to reproduce. An atomic transaction writes the unified lead, webhook receipt, state history and outbox entry. The unique receipt key is the source plus its event ID. Repeating the same payload returns the receipt. Changing its payload produces HTTP 409. Concurrent repeats can use extra model calls while the database commits one result.
- **Exact identity matching.** A shared normalized email, international phone number or Instagram handle links the sources. Usable email and phone values may also come from a grounded, explicit first-person contact phrase. A conflict across existing identities goes to sales. Leads with no shared identifier remain separate. Identity fields in this synthetic sandbox represent sender-supplied data.
- **Outbound simulation.** Approved templates use a fixed catalog label, at most two clarifying questions or sandbox calendar data. Hot offers hold two message slots for the offer and confirmation. Sales receives sensitive enquiries, suspected prompt injection, model-only opt-out suggestions, failed qualification and interested leads with no private contact. Comments stay off the automatic delivery path.
- **Timing and limits.** Three simulated messages per lead lifetime cover one initial clarification or follow-up, an offer and a booking confirmation. The workflow parks unanswered clarifications after 48 hours with their conservative score. Demo calendar slots follow a weekday India Standard Time schedule. Reservation and confirmation are recorded locally.
- **Retries and audit.** Delivery retries after 5 and 10 seconds, then queues a handover. SQLite retries transient failures before returning a retryable 503. A separate redacted spool records failed CRM writes when it can be written, and the source can replay the original event. Activity records input fingerprints, source, field presence, response outcome, model/prompt, decisions and simulated actions. Raw free text and contact values are excluded from the activity log. The CRM stores the contact and accepted facts needed to route or review leads.

The local API binds to loopback and the hosted API requires a project-specific access key. Both are intended for synthetic data. The simulator uses a transactional delivery ledger. A live channel would need verified identities, authenticated webhooks, encrypted contact storage and a provider that accepts stable idempotency keys.

## Evidence and design notes

- [Workflow diagram](docs/workflow.md) and [scoring rubric](docs/scoring.md)
- [Versioned prompt pack and schemas](src/leadflow/prompts/README.md)
- [Synthetic dataset](eval/leads.jsonl), [evaluation harness](eval/run.py) and [evaluation report](docs/evaluation.md) with [measured results](eval/results.json)
- [Mini PRD](docs/prd.md) and [reflection](docs/reflection.md)

```bash
uv run --locked python eval/run.py
```

The harness uses a fresh SQLite database for each prompt, a fixed business clock and the same labelled events. It writes JSON traces and a Markdown report under `eval/local/`. The tracked report explains the results and remaining errors.

AI assistance disclosure. Codex assisted with implementation, synthetic fixture design, documentation and test construction. The evaluation harness calls the configured model and derives its metrics from the resulting CRM and delivery records.
