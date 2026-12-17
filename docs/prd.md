# Mini PRD

## Problem and users

A small services agency receives sales enquiries in Instagram and on its website. During busy periods, staff copy partially qualified messages into a spreadsheet and decide whom to chase. The first response takes longer, multiple team members can contact the same person, and an urgent funded lead can get buried.

A sales coordinator needs a prioritized queue with the original channel, facts, reason and action history in one place. A prospect needs a relevant next step and a way to decline messages. The agency owner needs to see where automation speeds up replies and where it creates avoidable handovers.

## First release

The workflow accepts webhook-shaped website and Instagram events. It extracts the service need, budget, timeline, authority, company, location and contact information, then links identities by shared normalized identifiers. A controlled rubric determines priority and records the evidence. Validated intake, scoring and queueing run automatically.

A Hot lead with a private channel gets two sandbox consultation choices and can reply with an exact booking command. A credible buyer with missing details gets one clarification containing up to two questions. A Warm lead with enough detail for an initial conversation receives a tailored message about the relevant service. Cold leads are parked. If the lead never answers a clarification, it expires after 48 hours and retains a conservative score.

A coordinator owns complaints, abuse, requests for a person, identity conflicts, low-confidence results and exhausted retries. The queue shows the assigned team, priority, handover reason and recent activity. During a pilot, the coordinator records acceptance time and the eventual qualification or booking outcome, and handles opt-outs immediately. The prototype shows the sales queue and decision history through a local API and CLI.

## Pilot outcomes

| Metric | Definition | Initial target |
| --- | --- | --- |
| Speed to first action | P95 from accepted webhook to recorded outreach or handover | Under 60 seconds |
| Hot capture | Share of human-labelled Hot enquiries that received a booking offer or immediate sales handover | At least 90% |
| Handover acceptance | Share of handovers acknowledged by a coordinator within one business hour | At least 85% |
| Booking completion | Share of valid slot selections that reach a confirmed reservation | At least 95% in the sandbox |
| Contact quality | Duplicate sends and sends after a recorded opt-out | Zero in replay and pilot audits |

Show volume and confidence alongside these rates. Compare each channel and language cohort with human labels before widening rollout. Track false negatives and the number of reviews per coordinator per day.

## Risks and rollout

Incorrect identity linking can expose message history or chase the wrong person. Exact identifiers link enquiries in the sandbox. A live pilot would verify ownership and require coordinator review for conflicts. A suspected prompt attack or sensitive message goes to sales, and approved templates keep generated facts out of outbound copy.

Provider timeouts and calendar races can delay follow-up. Use durable local receipts, observe retry queues daily, and keep a human path for exhausted errors. A live deployment would add provider-level idempotency, an availability check at reservation time and channel-specific consent. Collect the minimum contact attributes required for outreach and define access and retention before using real data.

Start with synthetic replay, then run a shadow pilot alongside the existing manual queue. Enable automated booking after the team verifies Hot recall, queue capacity, contact permissions and booking reliability on real pilot outcomes.
