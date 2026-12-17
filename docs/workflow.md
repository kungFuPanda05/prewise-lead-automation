# Capture to action

```mermaid
flowchart TD
    IG["Instagram-style DM, comment, lead form"] --> Capture
    Web["Website form"] --> Capture
    Capture["Validate webhook and normalize the event"] --> Seen{"Source + event ID seen?"}
    Seen -->|"Same payload"| Receipt["Return the existing receipt"]
    Seen -->|"Different payload"| Conflict["HTTP 409"]
    Seen -->|"New event"| Gate["Inspect text for opt-out, sensitivity and instruction attempts"]
    Gate -->|"Ordinary or sanitized enquiry"| Agent["Qualification agent with versioned prompt and JSON schema"]
    Gate -->|"Exact booking reply, immediate suppression or handover"| Store
    Agent -->|"Valid supported evidence"| Store
    Agent -->|"Timeout or malformed output"| Retry["Retry transport, repair invalid JSON"]
    Retry -->|"Success"| Store
    Retry -->|"Attempts exhausted"| Fallback["Low-confidence fallback and LLM error ticket"]
    Fallback --> Store
    Store["Resolve identity and write CRM, receipt and audit in one SQLite transaction"] --> Score["Apply weighted scoring and confidence"]
    Store -->|"CRM error persists"| Spool["Redacted retry spool and HTTP 503"]
    Spool -. "Source retries original event" .-> Capture
    Score --> Route{"Apply permissions and routing policy"}
    Route -->|"Opt-out"| Suppress["Suppress future outreach and cancel pending messages"]
    Route -->|"Sensitive, suspicious, low confidence or identity conflict"| Sales["Sales review queue with owner and reason"]
    Route -->|"Cold"| Park["Park lead"]
    Route -->|"Warm or unclear fields with explicit interest"| Clarify["One clarification or tailored follow-up"]
    Route -->|"Hot with private contact"| Offer["Offer sandbox Google Meet slots"]
    Route -->|"Valid BOOK reply"| Book["Reserve slot and queue confirmation"]
    Clarify --> Outbox
    Offer --> Outbox
    Book --> Outbox
    Outbox["Persistent outbox checks lead status and message cap"] --> Send["Record simulated delivery once"]
    Send -->|"Delivery failed"| DelRetry["Retry after 5s and 10s"]
    DelRetry -->|"Due retry"| Outbox
    DelRetry -->|"Exhausted"| Sales
    Send -->|"Awaiting clarification for 48h"| Park
    Send -. "Lead replies through a webhook" .-> Capture
```

Each intake receipt carries the score, confidence, route and model trace. The sales queue exposes the lead owner and status. The activity log records the state transition and the handover reason, and the lead detail shows its message and calendar history.
