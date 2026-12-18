from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from .schema import Contact, Decision, Qualification, Status

DDL = """
CREATE TABLE IF NOT EXISTS leads (
    id TEXT PRIMARY KEY, source TEXT NOT NULL, contact TEXT NOT NULL,
    qualification TEXT NOT NULL, decision TEXT, status TEXT NOT NULL,
    owner TEXT NOT NULL, due_at TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS identities (
    kind TEXT NOT NULL, fingerprint TEXT NOT NULL, lead_id TEXT NOT NULL REFERENCES leads(id),
    PRIMARY KEY (kind, fingerprint)
);
CREATE TABLE IF NOT EXISTS inbound (
    source TEXT NOT NULL, event_id TEXT NOT NULL, fingerprint TEXT NOT NULL,
    lead_id TEXT NOT NULL REFERENCES leads(id), result TEXT NOT NULL, received_at TEXT NOT NULL,
    PRIMARY KEY (source, event_id)
);
CREATE TABLE IF NOT EXISTS activity (
    id INTEGER PRIMARY KEY, lead_id TEXT NOT NULL REFERENCES leads(id), ts TEXT NOT NULL,
    event TEXT NOT NULL, detail TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS activity_lead ON activity(lead_id, id);
CREATE TABLE IF NOT EXISTS outbox (
    id INTEGER PRIMARY KEY, lead_id TEXT NOT NULL REFERENCES leads(id), kind TEXT NOT NULL,
    channel TEXT NOT NULL, body TEXT NOT NULL, meta TEXT NOT NULL, status TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0, run_at TEXT NOT NULL, created_at TEXT NOT NULL,
    UNIQUE (lead_id, kind)
);
CREATE INDEX IF NOT EXISTS outbox_ready ON outbox(status, run_at);
CREATE TABLE IF NOT EXISTS deliveries (
    message_id INTEGER PRIMARY KEY REFERENCES outbox(id), delivered_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS bookings (
    lead_id TEXT PRIMARY KEY REFERENCES leads(id), start_at TEXT NOT NULL UNIQUE,
    reference TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS errors (
    id INTEGER PRIMARY KEY, lead_id TEXT REFERENCES leads(id), ts TEXT NOT NULL,
    stage TEXT NOT NULL, code TEXT NOT NULL, state TEXT NOT NULL, detail TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS hosted_demo_budget (day TEXT PRIMARY KEY, used INTEGER NOT NULL);
"""

ALLOWED_TRANSITIONS = {
    Status.NEW: {Status.QUALIFYING, Status.HANDED_OVER},
    Status.QUALIFYING: {Status.SCORED, Status.HANDED_OVER},
    Status.SCORED: {Status.QUALIFYING, Status.PARKED, Status.AWAITING_REPLY, Status.FOLLOWUP_SENT,
                    Status.BOOKING_OFFERED, Status.HANDED_OVER},
    Status.AWAITING_REPLY: {Status.QUALIFYING, Status.PARKED, Status.HANDED_OVER},
    Status.FOLLOWUP_SENT: {Status.QUALIFYING, Status.HANDED_OVER},
    Status.BOOKING_OFFERED: {Status.QUALIFYING, Status.BOOKED, Status.HANDED_OVER},
    Status.BOOKED: {Status.HANDED_OVER, Status.CLOSED},
    Status.PARKED: {Status.QUALIFYING, Status.HANDED_OVER, Status.CLOSED},
    Status.HANDED_OVER: {Status.CLOSED},
    Status.CLOSED: set(),
    Status.OPTED_OUT: set(),
}


class CRMUnavailable(Exception):
    pass


class EventConflict(Exception):
    pass


def to_json(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


class Store:
    def __init__(self, db: str | Path, pause=time.sleep):
        self.path = Path(db)
        self.spool_path = self.path.with_name(self.path.name + ".errors.jsonl")
        self.pause = pause
        self.path.parent.mkdir(parents=True, exist_ok=True)
        os.close(os.open(self.path, os.O_CREAT | os.O_WRONLY, 0o600))

        def initialize(conn):
            conn.execute("PRAGMA journal_mode = WAL")
            conn.executescript(DDL)

        self.run(initialize)

    def run(self, job, *, write=False):
        for attempt in range(3):
            try:
                with closing(sqlite3.connect(self.path, timeout=0.4)) as conn:
                    conn.row_factory = sqlite3.Row
                    conn.execute("PRAGMA foreign_keys = ON")
                    if write:
                        conn.execute("BEGIN IMMEDIATE")
                    result = job(conn)
                    conn.commit()
                    return result
            except sqlite3.OperationalError as error:
                if attempt == 2:
                    raise CRMUnavailable(getattr(error, "sqlite_errorname", "sqlite_unavailable")) from None
                self.pause(0.08 * 2 ** attempt)
        raise AssertionError("unreachable")

    def spool(self, detail: dict) -> None:
        # A separate append-only file remains usable when the SQLite database is locked.
        try:
            fd = os.open(self.spool_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            with os.fdopen(fd, "ab", buffering=0) as file:
                file.write((to_json(detail) + "\n").encode())
        except OSError:
            # Return the original retryable failure if the disk also cannot accept a spool.
            return


@dataclass
class Lead:
    id: str
    source: str
    contact: Contact
    qualification: Qualification
    decision: Decision | None
    status: Status
    owner: str
    due_at: str | None
    created_at: str
    updated_at: str

    @classmethod
    def get(cls, conn, lead_id: str) -> Lead | None:
        row = conn.execute("SELECT * FROM leads WHERE id = ?", (lead_id,)).fetchone()
        if row is None:
            return None
        return cls(
            row["id"], row["source"], Contact.model_validate_json(row["contact"]),
            Qualification.model_validate_json(row["qualification"]),
            Decision.model_validate_json(row["decision"]) if row["decision"] else None,
            Status(row["status"]), row["owner"], row["due_at"], row["created_at"], row["updated_at"],
        )

    @classmethod
    def new(cls, conn, source: str, now: str) -> Lead:
        lead = cls(uuid4().hex, source, Contact(), Qualification(), None, Status.NEW, "automation", None, now, now)
        conn.execute(
            "INSERT INTO leads VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (lead.id, source, lead.contact.model_dump_json(), lead.qualification.model_dump_json(),
             None, lead.status, lead.owner, None, now, now),
        )
        audit(conn, lead.id, now, "created", {"source": source})
        return lead

    def save(self, conn, now: str) -> None:
        self.updated_at = now
        conn.execute(
            "UPDATE leads SET contact=?, qualification=?, decision=?, status=?, owner=?, due_at=?, updated_at=? WHERE id=?",
            (self.contact.model_dump_json(), self.qualification.model_dump_json(),
             self.decision.model_dump_json() if self.decision else None, self.status, self.owner,
             self.due_at, now, self.id),
        )

    def transition(self, conn, state: Status, now: str) -> None:
        if state == self.status:
            return
        if self.status == Status.OPTED_OUT or (
            state != Status.OPTED_OUT and state not in ALLOWED_TRANSITIONS[self.status]
        ):
            raise ValueError(f"invalid lead transition {self.status} -> {state}")
        audit(conn, self.id, now, "transition", {"from": self.status, "to": state})
        self.status = state


def audit(conn, lead_id: str, now: str, event: str, detail: dict) -> None:
    conn.execute(
        "INSERT INTO activity(lead_id, ts, event, detail) VALUES (?, ?, ?, ?)",
        (lead_id, now, event, to_json(detail)),
    )


def error_queue(conn, lead_id: str, now: str, stage: str, code: str, state: str, detail: dict) -> None:
    conn.execute(
        "INSERT INTO errors(lead_id, ts, stage, code, state, detail) VALUES (?, ?, ?, ?, ?, ?)",
        (lead_id, now, stage, code, state, to_json(detail)),
    )


def identities_for(contact: Contact) -> list[tuple[str, str]]:
    return [(kind, digest(value)) for kind, value in contact.identities()]


def find_matches(conn, contact: Contact) -> list[str]:
    matches = set()
    for kind, fingerprint in identities_for(contact):
        row = conn.execute(
            "SELECT lead_id FROM identities WHERE kind=? AND fingerprint=?", (kind, fingerprint)
        ).fetchone()
        if row:
            matches.add(row["lead_id"])
    return sorted(matches)


def record_identities(conn, lead_id: str, contact: Contact) -> None:
    conn.executemany(
        "INSERT OR IGNORE INTO identities VALUES (?, ?, ?)",
        [(kind, value, lead_id) for kind, value in identities_for(contact)],
    )
