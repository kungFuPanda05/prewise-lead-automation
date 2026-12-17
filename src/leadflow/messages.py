from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from .schema import Qualification, ServiceType, stamp
from .store import to_json

BUSINESS_ZONE = ZoneInfo("Asia/Kolkata")
CLARIFY_HOURS = 48
MESSAGE_CAP = 3

SERVICE_LABELS = {
    ServiceType.WEBSITE: "website project",
    ServiceType.AUTOMATION: "automation project",
    ServiceType.INTEGRATION: "integration project",
    ServiceType.ANALYTICS: "analytics project",
}


def new_slots(conn, now: datetime) -> list[str]:
    occupied = {row[0] for row in conn.execute("SELECT start_at FROM bookings WHERE start_at >= ?", (stamp(now),))}
    slots = []
    today = now.astimezone(BUSINESS_ZONE).date()
    for offset in range(1, 8):
        day = today + timedelta(days=offset)
        if day.weekday() >= 5:
            continue
        for hour in (11, 15):
            iso = stamp(datetime.combine(day, time(hour), BUSINESS_ZONE))
            if iso not in occupied:
                slots.append(iso)
            if len(slots) == 2:
                return slots
    return slots


def display_slot(iso: str) -> str:
    return datetime.fromisoformat(iso).astimezone(BUSINESS_ZONE).strftime("%a %d %b at %H:%M IST")


def offer_copy(slots: list[str]) -> str:
    options = " ".join(f"Option {index}: {display_slot(slot)}." for index, slot in enumerate(slots, 1))
    reply = "BOOK 1 or BOOK 2" if len(slots) == 2 else "BOOK 1"
    return f"We can discuss your project in a 30-minute Google Meet consultation. {options} Reply {reply} to request a slot. We will confirm after checking availability."


def demo_meeting_url(reference: str) -> str:
    return f"https://meet.example.com/{reference.lower()}"


def confirmation_copy(slot: str, reference: str) -> str:
    return (f"Your 30-minute Google Meet consultation is reserved in our demo calendar for {display_slot(slot)}. "
            f"Demo booking reference {reference}. Sandbox meeting URL {demo_meeting_url(reference)}.")


def warm_copy(q: Qualification) -> str:
    label = SERVICE_LABELS[q.service]
    return (f"Thanks for asking about your {label}. If you'd like, reply with your first priority "
            "so we can suggest what to discuss in an initial consultation.")


def clarify_copy(q: Qualification, questions: list[str]) -> str:
    label = SERVICE_LABELS.get(q.service)
    greeting = f"Thanks for asking about your {label}." if label else "Thanks for your enquiry."
    return greeting + " " + " ".join(questions)


def queued_count(conn, lead_id: str) -> int:
    return conn.execute(
        "SELECT count(*) FROM outbox WHERE lead_id=? AND status IN ('pending','sent')", (lead_id,)
    ).fetchone()[0]


def queue(conn, lead_id: str, now: str, kind: str, channel: str, body: str, meta=None) -> bool:
    if queued_count(conn, lead_id) >= MESSAGE_CAP:
        return False
    result = conn.execute(
        "INSERT OR IGNORE INTO outbox(lead_id,kind,channel,body,meta,status,run_at,created_at)"
        " VALUES(?,?,?,?,?,'pending',?,?)",
        (lead_id, kind, channel, body, to_json(meta or {}), now, now),
    )
    return result.rowcount == 1
