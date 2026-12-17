from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import Callable

from .extractor import Extractor, Qualified, skip_model
from .messages import (
    BUSINESS_ZONE, CLARIFY_HOURS, MESSAGE_CAP, clarify_copy, confirmation_copy, demo_meeting_url, new_slots, offer_copy,
    queue, queued_count, warm_copy,
)
from .policy import REVIEW_THRESHOLD, inspect_message, open_questions, private_channel, score_lead
from .schema import BOOK_REPLY, Contact, Intent, LeadEvent, Qualification, Risk, Score, ServiceType, Status, stamp, utc_now
from .store import (
    CRMUnavailable, EventConflict, Lead, Store, audit, digest, error_queue, find_matches, record_identities, to_json,
)


class DeliveryUnavailable(Exception):
    """The simulator uses this exception to exercise retry and dead-letter handling."""


def prior_result(conn, event: LeadEvent, fingerprint: str) -> dict | None:
    row = conn.execute(
        "SELECT fingerprint,result FROM inbound WHERE source=? AND event_id=?",
        (event.source, event.event_id),
    ).fetchone()
    if not row:
        return None
    if row["fingerprint"] != fingerprint:
        raise EventConflict("this source already used the event ID with a different payload")
    result = json.loads(row["result"])
    result["status"] = Lead.get(conn, result["lead_id"]).status
    return {**result, "replayed": True}


def merge_contact(old: Contact, new: Contact) -> Contact:
    fields = old.model_dump(exclude_none=True) | new.model_dump(exclude_none=True)
    return Contact.model_validate(fields)


def merge_facts(old: Qualification, new: Qualification) -> Qualification:
    fields = old.model_dump()
    for name in ("budget", "timeline", "decision_maker", "company", "location"):
        value = getattr(new, name)
        if value is not None:
            fields[name] = value
    if new.intent != Intent.UNCLEAR:
        fields["intent"] = new.intent
    if new.need and (new.service != ServiceType.UNKNOWN or not old.need):
        fields.update(need=new.need, service=new.service)
    return Qualification.model_validate(fields)


def cancel_pending(conn, lead_id: str, keep: tuple[str, ...] = ()) -> None:
    rows = conn.execute("SELECT id,kind FROM outbox WHERE lead_id=? AND status='pending'", (lead_id,)).fetchall()
    cancelled = [(row["id"],) for row in rows if row["kind"] not in keep]
    conn.executemany("UPDATE outbox SET status='cancelled' WHERE id=?", cancelled)
    conn.executemany(
        "UPDATE errors SET state='cancelled' WHERE stage='delivery' AND state='retry_scheduled' "
        "AND json_extract(detail,'$.outbox_id')=?", cancelled,
    )


def handover(conn, lead: Lead, now: str, reason: str) -> str:
    cancel_pending(conn, lead.id)
    if lead.status not in {Status.OPTED_OUT, Status.CLOSED}:
        if lead.status != Status.HANDED_OVER:
            lead.transition(conn, Status.HANDED_OVER, now)
            lead.owner = "sales-queue"
        lead.due_at = None
    audit(conn, lead.id, now, "handover", {"reason": reason, "owner": lead.owner})
    return "human_review"


def opt_out(conn, lead: Lead, now: str) -> str:
    cancel_pending(conn, lead.id)
    lead.transition(conn, Status.OPTED_OUT, now)
    lead.due_at = None
    audit(conn, lead.id, now, "suppressed", {"reason": "opt_out"})
    return "opt_out"


class Workflow:
    def __init__(self, store: Store, extractor: Extractor, clock: Callable[[], datetime] = utc_now,
                 delivery_check: Callable[[str, int], None] | None = None):
        self.store = store
        self.extractor = extractor
        self.clock = clock
        self.delivery_check = delivery_check

    def ingest(self, event: LeadEvent) -> dict:
        received_at = stamp(self.clock())
        fingerprint = digest(to_json(event.model_dump(mode="json")))
        try:
            previous = self.store.run(lambda conn: prior_result(conn, event, fingerprint))
            if previous:
                return previous
            inspection = inspect_message(event.message)
            booking_choice = BOOK_REPLY.fullmatch(inspection.text)
            matches = self.store.run(lambda conn: find_matches(conn, event.contact))
            blocked = len(matches) > 1
            if len(matches) == 1:
                existing = self.store.run(lambda conn: Lead.get(conn, matches[0]))
                blocked = existing.status in {Status.OPTED_OUT, Status.HANDED_OVER, Status.BOOKED, Status.CLOSED}
            qualified = (skip_model(event, inspection) if blocked or booking_choice
                         else self.extractor.qualify(event, inspection))
            result = self.store.run(
                lambda conn: self._accept(conn, event, fingerprint, qualified, booking_choice, received_at),
                write=True,
            )
        except CRMUnavailable as error:
            self.store.spool({"stage": "crm", "code": str(error), "state": "source_retry_required",
                              "source": event.source, "fingerprint": fingerprint, "ts": stamp(self.clock())})
            raise

        if not result["replayed"]:
            self.dispatch(result["lead_id"])
            try:
                result["status"] = self.store.run(lambda conn: Lead.get(conn, result["lead_id"]).status)
            except CRMUnavailable:
                # The inbox and outbox already committed; report the last known status.
                pass
        return result

    def _accept(self, conn, event, fingerprint, qualified: Qualified, choice, received_at: str) -> dict:
        previous = prior_result(conn, event, fingerprint)
        if previous:
            return previous

        now = self.clock()
        when = stamp(now)
        matches = find_matches(conn, qualified.contact)
        lead = Lead.get(conn, matches[0]) if matches else Lead.new(conn, event.source, when)
        already_scored = lead.decision is not None

        audit(conn, lead.id, when, "intake", {
            "source": event.source, "channel": event.channel, "fingerprint": fingerprint,
            "received_at": received_at, "message_chars": len(event.message), "contact_fields": sorted(event.contact.model_dump(exclude_none=True)),
        })
        audit(conn, lead.id, when, "qualification", {
            "model": qualified.model, "prompt": qualified.prompt, "risk": qualified.risk,
            "attempts": qualified.attempts, "fallback": qualified.failed,
            "grounded_span_fields": sorted(qualified.facts.model_dump(exclude_none=True).keys() - {"service", "intent"}),
        })
        if qualified.failed:
            error_queue(conn, lead.id, when, "llm", "qualification_exhausted", "needs_review",
                        {"attempts": [attempt["outcome"] for attempt in qualified.attempts]})

        if len(matches) > 1:
            for lead_id in matches:
                match = Lead.get(conn, lead_id)
                if qualified.risk == Risk.OPT_OUT:
                    opt_out(conn, match, when)
                else:
                    handover(conn, match, when, "identity_conflict")
                match.save(conn, when)
            lead = Lead.get(conn, lead.id)
            error_queue(conn, lead.id, when, "crm", "identity_conflict", "needs_review",
                        {"matched_lead_ids": matches})
            route = "opt_out" if qualified.risk == Risk.OPT_OUT else "human_review"
        else:
            lead.contact = merge_contact(lead.contact, qualified.contact)
            record_identities(conn, lead.id, qualified.contact)
            if qualified.risk in {Risk.SENSITIVE, Risk.OPT_OUT}:
                lead.qualification = merge_facts(lead.qualification, qualified.facts)
            route = self._process(conn, lead, event, qualified, choice, now)

        if lead.decision is None:
            lead.decision = score_lead(lead.qualification, now.astimezone(BUSINESS_ZONE).date(),
                                       model_failed=qualified.failed)
        lead.save(conn, when)
        result = {
            "lead_id": lead.id, "route": route, "status": lead.status, "replayed": False,
            "matched_existing": already_scored, "decision": lead.decision.model_dump(mode="json"),
            "model": qualified.model, "prompt": qualified.prompt, "attempts": qualified.attempts,
        }
        audit(conn, lead.id, when, "decision", {"route": route, **result["decision"]})
        conn.execute("INSERT INTO inbound VALUES (?, ?, ?, ?, ?, ?)",
                     (event.source, event.event_id, fingerprint, lead.id, to_json(result), received_at))
        return result

    def _process(self, conn, lead: Lead, event: LeadEvent, qualified: Qualified, choice, now: datetime) -> str:
        when = stamp(now)
        if lead.status == Status.OPTED_OUT or qualified.risk == Risk.OPT_OUT:
            return opt_out(conn, lead, when)
        if qualified.risk == Risk.SENSITIVE:
            return handover(conn, lead, when, "sensitive_enquiry")
        if lead.status in {Status.HANDED_OVER, Status.BOOKED, Status.CLOSED}:
            return {Status.HANDED_OVER: "human_review", Status.BOOKED: "booked", Status.CLOSED: "closed"}[lead.status]

        booking_channel = private_channel(lead.contact, event.channel)
        if qualified.risk == Risk.NONE and lead.status == Status.BOOKING_OFFERED:
            reservation = conn.execute("SELECT 1 FROM bookings WHERE lead_id=?", (lead.id,)).fetchone()
            if reservation:
                return "booking_confirm"
            if choice and booking_channel:
                return self._book(conn, lead, int(choice[1]), now, booking_channel)

        previous_status = lead.status
        lead.transition(conn, Status.QUALIFYING, when)
        lead.qualification = merge_facts(lead.qualification, qualified.facts)
        lead.decision = score_lead(lead.qualification, now.astimezone(BUSINESS_ZONE).date(),
                                   model_failed=qualified.failed)
        lead.transition(conn, Status.SCORED, when)

        if qualified.risk == Risk.INJECTION:
            return handover(conn, lead, when, "possible_prompt_injection")
        if qualified.failed or lead.decision.confidence < REVIEW_THRESHOLD:
            return handover(conn, lead, when, "low_confidence")
        if lead.decision.score == Score.HOT:
            if not booking_channel:
                return handover(conn, lead, when, "no_private_contact")
            lead.due_at = None
            cancel_pending(conn, lead.id, ("booking_offer", "booking_confirm"))
            return self._offer(conn, lead, booking_channel, now)

        cancel_pending(conn, lead.id, ("clarification", "warm_followup"))
        return self._follow_up(conn, lead, booking_channel, previous_status, when)

    def _offer(self, conn, lead: Lead, channel: str, now: datetime) -> str:
        when = stamp(now)
        offer = conn.execute("SELECT * FROM outbox WHERE lead_id=? AND kind='booking_offer'", (lead.id,)).fetchone()
        if offer and offer["status"] in {"sent", "pending"}:
            if offer["status"] == "sent":
                lead.transition(conn, Status.BOOKING_OFFERED, when)
            return "booking_offer"
        if offer or queued_count(conn, lead.id) + 2 > MESSAGE_CAP:
            return handover(conn, lead, when, "booking_limit_reached")
        slots = new_slots(conn, now)
        if not slots:
            return handover(conn, lead, when, "no_demo_slots")
        queue(conn, lead.id, when, "booking_offer", channel, offer_copy(slots), {"slots": slots})
        return "booking_offer"

    def _follow_up(self, conn, lead: Lead, channel: str | None, previous: Status, when: str) -> str:
        q = lead.qualification
        interested = q.intent == Intent.COMMERCIAL and q.service != ServiceType.OTHER
        if not interested:
            cancel_pending(conn, lead.id)
            lead.due_at = None
            lead.transition(conn, Status.PARKED, when)
            return "park"
        if not channel:
            return handover(conn, lead, when, "no_private_contact")

        existing = conn.execute(
            "SELECT kind,status FROM outbox WHERE lead_id=? AND kind IN ('clarification','warm_followup')",
            (lead.id,),
        ).fetchone()
        if existing:
            if existing["status"] == "pending":
                return existing["kind"]
            if existing["status"] == "sent":
                state = Status.AWAITING_REPLY if previous == Status.AWAITING_REPLY else Status.FOLLOWUP_SENT
                lead.transition(conn, state, when)
                return "awaiting_reply" if state == Status.AWAITING_REPLY else "followup_already_sent"
            return handover(conn, lead, when, "prior_outreach_cancelled")
        questions = open_questions(q)
        kind = "clarification" if questions else "warm_followup"
        body = clarify_copy(q, questions) if questions else warm_copy(q)
        if queue(conn, lead.id, when, kind, channel, body):
            return kind
        return handover(conn, lead, when, "message_limit_reached")

    def _book(self, conn, lead: Lead, choice: int, now: datetime, channel: str) -> str:
        when = stamp(now)
        row = conn.execute(
            "SELECT meta FROM outbox WHERE lead_id=? AND kind='booking_offer' AND status='sent'", (lead.id,)
        ).fetchone()
        slots = json.loads(row["meta"])["slots"] if row else []
        if choice > len(slots) or slots[choice - 1] <= when:
            return handover(conn, lead, when, "booking_option_expired")
        selected = slots[choice - 1]
        reference = f"DEMO-{lead.id[:8].upper()}"
        reservation = conn.execute(
            "INSERT OR IGNORE INTO bookings VALUES (?, ?, ?, ?)", (lead.id, selected, reference, when)
        )
        if not reservation.rowcount:
            return handover(conn, lead, when, "booking_slot_taken")
        if not queue(conn, lead.id, when, "booking_confirm", channel, confirmation_copy(selected, reference)):
            conn.execute("DELETE FROM bookings WHERE lead_id=?", (lead.id,))
            return handover(conn, lead, when, "message_limit_reached")
        audit(conn, lead.id, when, "calendar_reserved", {"venue": "google_meet_simulation", "slot": selected})
        return "booking_confirm"

    def dispatch(self, lead_id: str | None = None) -> int:
        sent = 0
        try:
            while True:
                now = self.clock()
                delivered = self.store.run(lambda conn: self._deliver_one(conn, now, lead_id), write=True)
                if delivered is None:
                    return sent
                sent += delivered
        except CRMUnavailable as error:
            self.store.spool({"stage": "dispatch", "code": str(error), "state": "outbox_retained",
                              "lead_id": lead_id, "ts": stamp(self.clock())})
            return sent

    def _deliver_one(self, conn, now: datetime, lead_id: str | None) -> int | None:
        when = stamp(now)
        if lead_id:
            row = conn.execute(
                "SELECT * FROM outbox WHERE status='pending' AND run_at<=? AND lead_id=? ORDER BY id LIMIT 1",
                (when, lead_id),
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT * FROM outbox WHERE status='pending' AND run_at<=? ORDER BY id LIMIT 1", (when,)
            ).fetchone()
        if row is None:
            return None
        lead = Lead.get(conn, row["lead_id"])
        if lead.status in {Status.OPTED_OUT, Status.HANDED_OVER, Status.CLOSED}:
            cancel_pending(conn, lead.id)
            return 0

        attempt = row["attempts"] + 1
        try:
            if self.delivery_check:
                self.delivery_check(row["kind"], attempt)
        except DeliveryUnavailable:
            stopped = attempt == 3
            next_run = stamp(now + timedelta(seconds=5 * 2 ** (attempt - 1)))
            conn.execute("UPDATE outbox SET attempts=?,status=?,run_at=? WHERE id=?",
                         (attempt, "failed" if stopped else "pending", next_run, row["id"]))
            error_queue(conn, lead.id, when, "delivery", "simulated_transport_error",
                        "needs_review" if stopped else "retry_scheduled", {"outbox_id": row["id"], "attempt": attempt})
            if stopped:
                conn.execute("UPDATE errors SET state='superseded' WHERE stage='delivery' AND lead_id=? "
                             "AND state='retry_scheduled' AND json_extract(detail,'$.outbox_id')=?",
                             (lead.id, row["id"]))
                handover(conn, lead, when, "delivery_exhausted")
                lead.save(conn, when)
            return 0

        conn.execute("INSERT INTO deliveries VALUES (?, ?)", (row["id"], when))
        conn.execute("UPDATE outbox SET attempts=?,status='sent' WHERE id=?", (attempt, row["id"]))
        conn.execute("UPDATE errors SET state='resolved' WHERE stage='delivery' AND lead_id=? "
                     "AND state='retry_scheduled' AND json_extract(detail,'$.outbox_id')=?",
                     (lead.id, row["id"]))
        state = {
            "clarification": Status.AWAITING_REPLY, "warm_followup": Status.FOLLOWUP_SENT,
            "booking_offer": Status.BOOKING_OFFERED, "booking_confirm": Status.BOOKED,
        }[row["kind"]]
        lead.due_at = stamp(now + timedelta(hours=CLARIFY_HOURS)) if state == Status.AWAITING_REPLY else None
        lead.transition(conn, state, when)
        lead.save(conn, when)
        audit(conn, lead.id, when, "simulated_delivery", {"kind": row["kind"], "outbox_id": row["id"],
                                                          "channel": row["channel"], "attempt": attempt})
        return 1

    def tick(self) -> dict:
        now = self.clock()

        def expire(conn):
            when = stamp(now)
            rows = conn.execute("SELECT id FROM leads WHERE status=? AND due_at<=?",
                                (Status.AWAITING_REPLY, when)).fetchall()
            for row in rows:
                lead = Lead.get(conn, row["id"])
                lead.due_at = None
                lead.transition(conn, Status.PARKED, when)
                lead.save(conn, when)
                audit(conn, lead.id, when, "clarification_expired", {
                    "action": "park", "score": lead.decision.score, "reason": "No reply within 48 hours",
                })
            return len(rows)

        expired = self.store.run(expire, write=True)
        return {"expired_clarifications": expired, "simulated_deliveries": self.dispatch()}

    def inspect(self, lead_id: str) -> dict | None:
        def read(conn):
            lead = Lead.get(conn, lead_id)
            if not lead:
                return None
            history = [
                {**dict(row), "detail": json.loads(row["detail"])}
                for row in conn.execute("SELECT ts,event,detail FROM activity WHERE lead_id=? ORDER BY id", (lead_id,))
            ]
            sources = [row[0] for row in conn.execute(
                "SELECT DISTINCT source FROM inbound WHERE lead_id=? ORDER BY source", (lead_id,))]
            booking = conn.execute("SELECT start_at,reference FROM bookings WHERE lead_id=?", (lead_id,)).fetchone()
            return {
                "id": lead.id, "source": lead.source, "sources": sources, "status": lead.status,
                "owner": lead.owner, "created_at": lead.created_at, "updated_at": lead.updated_at,
                "due_at": lead.due_at, "contact_fields": sorted(lead.contact.model_dump(exclude_none=True)),
                "qualification": lead.qualification.model_dump(mode="json"),
                "decision": lead.decision.model_dump(mode="json") if lead.decision else None,
                "outbox": [dict(row) for row in conn.execute(
                    "SELECT id,kind,channel,body,status,attempts,run_at FROM outbox WHERE lead_id=? ORDER BY id",
                    (lead_id,))],
                "booking": {**dict(booking), "venue": "google_meet_simulation",
                            "meeting_url": demo_meeting_url(booking["reference"])} if booking else None,
                "activity": history,
            }
        return self.store.run(read)

    def errors(self) -> dict:
        database = self.store.run(lambda conn: [
            {**dict(row), "detail": json.loads(row["detail"])}
            for row in conn.execute("SELECT * FROM errors ORDER BY id")
        ])
        spool = []
        if self.store.spool_path.exists():
            spool = [json.loads(line) for line in self.store.spool_path.read_text(encoding="utf-8").splitlines() if line]
        return {"database": database, "spool": spool}

    def review_queue(self) -> list[dict]:
        return self.store.run(lambda conn: [
            {**dict(row), "decision": json.loads(row["decision"])} for row in conn.execute(
                "SELECT id,source,status,owner,decision,updated_at FROM leads WHERE status=? ORDER BY updated_at DESC",
                (Status.HANDED_OVER,),
            )
        ])
