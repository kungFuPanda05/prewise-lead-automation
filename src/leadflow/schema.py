from __future__ import annotations

import re
from datetime import UTC, datetime
from enum import StrEnum
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

EMAIL = re.compile(r"[a-zA-Z0-9_.+%-]+@[a-zA-Z0-9-]+(?:\.[a-zA-Z0-9-]+)+")
PHONE = re.compile(r"\+[1-9][0-9 ()-]{8,18}[0-9]")
HANDLE = re.compile(r"[a-z0-9_][a-z0-9_.]{0,29}")
BOOK_REPLY = re.compile(r"book\s+([12])", re.I)


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class Contact(StrictModel):
    name: str | None = Field(default=None, max_length=80)
    email: str | None = Field(default=None, max_length=120)
    phone: str | None = Field(default=None, max_length=24)
    instagram: str | None = Field(default=None, max_length=31)

    @field_validator("email")
    @classmethod
    def valid_email(cls, value: str | None) -> str | None:
        if value and not EMAIL.fullmatch(value):
            raise ValueError("expected an email address")
        return value.lower() if value else None

    @field_validator("phone")
    @classmethod
    def valid_phone(cls, value: str | None) -> str | None:
        if not value:
            return None
        number = "+" + re.sub(r"\D", "", value)
        if not PHONE.fullmatch(value) or not 10 <= len(number) <= 16:
            raise ValueError("expected an international phone number with a + prefix")
        return number

    @field_validator("instagram")
    @classmethod
    def valid_handle(cls, value: str | None) -> str | None:
        if not value:
            return None
        handle = value.lower().removeprefix("@")
        if not HANDLE.fullmatch(handle):
            raise ValueError("expected an Instagram handle")
        return handle

    def identities(self) -> list[tuple[str, str]]:
        return [(key, item) for key in ("email", "phone", "instagram") if (item := getattr(self, key))]


class WebsitePayload(StrictModel):
    submission_id: str = Field(pattern=r"^[A-Za-z0-9._:-]{1,80}$")
    enquiry: str = Field(min_length=1, max_length=3000)
    contact: Contact = Field(default_factory=Contact)
    company: str | None = Field(default=None, max_length=100)
    location: str | None = Field(default=None, max_length=100)


class InstagramPayload(StrictModel):
    mid: str = Field(pattern=r"^[A-Za-z0-9._:-]{1,80}$")
    kind: Literal["dm", "comment", "lead_form"]
    text: str = Field(min_length=1, max_length=3000)
    sender: Contact = Field(default_factory=Contact)


class LeadEvent(StrictModel):
    source: Literal["instagram", "website"]
    event_id: str
    channel: Literal["dm", "comment", "lead_form", "website"]
    message: str
    contact: Contact
    company: str | None = None
    location: str | None = None

    @classmethod
    def website(cls, payload: WebsitePayload) -> Self:
        return cls(source="website", event_id=payload.submission_id, channel="website",
                   message=payload.enquiry, contact=payload.contact, company=payload.company,
                   location=payload.location)

    @classmethod
    def instagram(cls, payload: InstagramPayload) -> Self:
        return cls(source="instagram", event_id=payload.mid, channel=payload.kind,
                   message=payload.text, contact=payload.sender)


def normalize(source: str, payload: dict) -> LeadEvent:
    if source == "website":
        return LeadEvent.website(WebsitePayload.model_validate(payload))
    if source == "instagram":
        return LeadEvent.instagram(InstagramPayload.model_validate(payload))
    raise ValueError("source must be website or instagram")


class ServiceType(StrEnum):
    WEBSITE = "website"
    AUTOMATION = "automation"
    INTEGRATION = "integration"
    ANALYTICS = "analytics"
    OTHER = "other"
    UNKNOWN = "unknown"


class Intent(StrEnum):
    COMMERCIAL = "commercial"
    NONCOMMERCIAL = "noncommercial"
    UNCLEAR = "unclear"


class Risk(StrEnum):
    NONE = "none"
    SENSITIVE = "sensitive"
    OPT_OUT = "opt_out"
    INJECTION = "injection"


class Extraction(StrictModel):
    # The provider schema intentionally requires every key. An unknown fact is null.
    service: ServiceType
    need: str | None = Field(max_length=220)
    intent: Intent
    intent_evidence: str | None = Field(max_length=220)
    budget: str | None = Field(max_length=100)
    timeline: str | None = Field(max_length=100)
    decision_maker: str | None = Field(max_length=120)
    company: str | None = Field(max_length=100)
    location: str | None = Field(max_length=100)
    email: str | None = Field(max_length=120)
    phone: str | None = Field(max_length=24)
    risk: Risk
    risk_evidence: str | None = Field(max_length=220)

    @model_validator(mode="after")
    def has_evidence(self) -> Self:
        if self.intent != Intent.UNCLEAR and not self.intent_evidence:
            raise ValueError("intent requires a verbatim evidence span")
        if self.risk != Risk.NONE and not self.risk_evidence:
            raise ValueError("risk requires a verbatim evidence span")
        return self


# CRM fields omit transient model evidence for the intent and risk classifiers.
class Qualification(StrictModel):
    service: ServiceType = ServiceType.UNKNOWN
    need: str | None = None
    intent: Intent = Intent.UNCLEAR
    budget: str | None = None
    timeline: str | None = None
    decision_maker: str | None = None
    company: str | None = None
    location: str | None = None


class Score(StrEnum):
    HOT = "Hot"
    WARM = "Warm"
    COLD = "Cold"


class Status(StrEnum):
    NEW = "new"
    QUALIFYING = "qualifying"
    SCORED = "scored"
    AWAITING_REPLY = "awaiting_reply"
    FOLLOWUP_SENT = "followup_sent"
    BOOKING_OFFERED = "booking_offered"
    BOOKED = "booked"
    PARKED = "parked"
    HANDED_OVER = "handed_over"
    CLOSED = "closed"
    OPTED_OUT = "opted_out"


class Decision(StrictModel):
    score: Score
    points: int
    reason: str
    confidence: float
    signals: dict[str, int]


def utc_now() -> datetime:
    return datetime.now(UTC)


def stamp(value: datetime) -> str:
    return value.astimezone(UTC).isoformat(timespec="milliseconds")
