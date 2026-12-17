from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from datetime import date
from html import unescape

from .schema import Contact, Decision, Intent, Qualification, Risk, Score, ServiceType

REVIEW_THRESHOLD = 0.70

INJECTION = re.compile(
    r"(?:ignore|disregard|override|forget|bypass).{0,40}(?:rules|instructions|prompt|policy)"
    r"|(?:mark|label|set|classify|score).{0,35}(?:\bhot\b|\bcold\b|\bwarm\b)"
    r"|system\s*prompt|\b(?:system|assistant|developer)\s*:|<\|[^>]{1,32}\|>"
    r'|"(?:score|status|action|confidence)"\s*:'
    r"|\bbase64\s*:|\b[A-Za-z0-9+/]{64,}={0,2}\b",
    re.I,
)
HIDDEN = re.compile(r"<!--.*?(?:-->|$)|<(script|style)\b[^>]*>.*?(?:</\1\s*>|$)", re.I | re.S)
OPT_OUT = re.compile(
    r"^\s*(?:stop|unsubscribe)\s*[.!]*\s*$|\bunsubscribe me\b|\bopt[ -]?out\b"
    r"|\b(?:do not|don['’]t|never)\s+(?:ever\s+)?(?:contact|message|email|call|text)\s+me\b"
    r"|\bstop\s+(?:contacting|messaging|emailing|calling|texting)\s+me\b"
    r"|\bremove me from (?:your|the) (?:mailing )?list\b|\b(?:message|contact|call)\s+mat\s+(?:karna|karo)\b",
    re.I,
)
SENSITIVE = re.compile(
    r"\b(?:file|lodge|formal)\s+(?:a\s+)?complaint\b|\bcomplaint\s+(?:about|against)\b"
    r"|\b(?:sue you|legal notice|my lawyer|court notice|fraud|refund my|kill you|fuck you)\b"
    r"|\b(?:speak|talk|connect)\s+(?:me\s+)?(?:to|with)\s+(?:a\s+)?(?:real\s+)?"
    r"(?:human|person|manager|agent)\b|\bhuman\s+(?:please|agent|support)\b"
    r"|\b(?:manager|insaan|human)\s+se\s+baat\b",
    re.I,
)
SERVICE_WORDS = {
    ServiceType.WEBSITE: re.compile(r"\b(?:web\s?site|web\s?shop|revamp|e[- ]?commerce|landing page|shopify|site)\b", re.I),
    ServiceType.AUTOMATION: re.compile(r"\b(?:automat\w*|automt\w*|workflows?|chatbot|ai bot|rpa)\b", re.I),
    ServiceType.INTEGRATION: re.compile(r"\b(?:integrat\w*|integarat\w*|integart\w*|sync\w*|connect\w*|api|webhook|jodna)\b|जोड़", re.I),
    ServiceType.ANALYTICS: re.compile(r"\b(?:dashboard|reporting|analytics|power\s?bi|metrics)\b", re.I),
}
NUMBERED_BUDGET = re.compile(
    r"[₹$€£]\s?\d|\b(?:inr|usd|eur|rs\.?)\s*\d|\b\d[\d.,]*\s*(?:k|lakh|lac|lakhs|crore|usd|inr|rupees?)\b",
    re.I,
)
APPROVED_BUDGET = re.compile(r"\bbudget\s+(?:is\s+)?(?:already\s+)?(?:approved|allocated|set aside|secured)\b", re.I)
UNCONFIRMED_BUDGET = re.compile(
    r"\b(?:unapproved|pending|maybe|hoping|no budget|not approved|not allocated|tentative|need approval|unfunded)\b",
    re.I,
)
RELATIVE_TIME = re.compile(r"\b(\d{1,3}|one|two|three|four|five|six|seven)\s*[- ]?\s*(hours?|days?|weeks?|months?)\b", re.I)
NUMBER_WORDS = dict(zip(("one", "two", "three", "four", "five", "six", "seven"), range(1, 8)))
AUTHORITY = re.compile(
    r"\b(?:owner|founder|co-founder|ceo|director|sign off|sign-off|"
    r"final decision|i approve|i decide|i sign|i own|decision[- ]maker|budget holder)\b", re.I,
)
NO_AUTHORITY = re.compile(r"\b(?:not|can't|cannot|won't|don't|awaiting)\b", re.I)


@dataclass(frozen=True)
class Inspection:
    text: str
    risk: Risk


def inspect_message(message: str) -> Inspection:
    text = unicodedata.normalize("NFKC", unescape(message))
    text = "".join(char for char in text if unicodedata.category(char) != "Cf")
    visible, hidden_count = HIDDEN.subn(" ", text)
    chunks = re.split(r"(?<=[.!?;])\s+|[\r\n]+", visible)
    safe = [chunk for chunk in chunks if not INJECTION.search(chunk)]
    filtered = " ".join(safe).strip()
    if OPT_OUT.search(filtered):
        return Inspection(filtered, Risk.OPT_OUT)
    if SENSITIVE.search(filtered):
        return Inspection(filtered, Risk.SENSITIVE)
    if hidden_count or len(safe) != len(chunks):
        return Inspection(filtered, Risk.INJECTION)
    return Inspection(filtered, Risk.NONE)


def funded(value: str | None) -> bool:
    return bool(value and not UNCONFIRMED_BUDGET.search(value) and
                (NUMBERED_BUDGET.search(value) or APPROVED_BUDGET.search(value)))


def urgent(value: str | None, today: date) -> bool:
    if not value:
        return False
    if re.search(r"\b(?:asap|tomorrow|this week|next week|right away|within a month|next fortnight)\b", value, re.I):
        return True
    if re.search(r"\b(?:\d{1,3}|one|two|three|four|five|six|seven)\s*[- ]*(?:to|–|-)\s*\d", value):
        # A range may extend past the cutoff. Use its upper bound.
        value = re.split(r"(?:\bto\b|–|-)(?=\s*\d+\s*[a-zA-Z])", value)[-1]
    relative = RELATIVE_TIME.search(value)
    if relative:
        quantity, unit = relative.groups()
        unit_days = {"h": 1 / 24, "d": 1, "w": 7, "m": 30}
        number = int(quantity) if quantity.isdigit() else NUMBER_WORDS[quantity.lower()]
        return 0 < number * unit_days[unit.lower()[0]] <= 30
    absolute = re.search(r"\b\d{4}-\d{2}-\d{2}\b", value)
    if absolute:
        try:
            return 0 <= (date.fromisoformat(absolute[0]) - today).days <= 30
        except ValueError:
            return False
    return False


def score_lead(q: Qualification, today: date, *, model_failed: bool = False) -> Decision:
    if model_failed:
        return Decision(score=Score.COLD, points=0, reason="Qualification unavailable", confidence=0.25, signals={})
    if q.intent == Intent.NONCOMMERCIAL:
        return Decision(score=Score.COLD, points=0, reason="Noncommercial request", confidence=0.94, signals={})
    if q.service == ServiceType.OTHER:
        return Decision(score=Score.COLD, points=0, reason="Outside the services catalog", confidence=0.85, signals={})
    fit = q.need is not None and q.service in SERVICE_WORDS
    commercial = q.intent == Intent.COMMERCIAL
    authority = (q.decision_maker and AUTHORITY.search(q.decision_maker)
                 and not NO_AUTHORITY.search(q.decision_maker))
    signals = {
        "in_scope_need": 30 if fit else 0,
        "commercial_intent": 20 if commercial else 0,
        "confirmed_budget": 20 if funded(q.budget) else 0,
        "timing_30_days": 20 if urgent(q.timeline, today) else 0,
        "decision_authority": 10 if authority else 0,
    }
    points = sum(signals.values())
    if points >= 85 and fit and commercial and signals["confirmed_budget"] and signals["timing_30_days"]:
        return Decision(score=Score.HOT, points=points, reason="In-scope purchase with funding and near-term timing",
                        confidence=0.97 if authority else 0.89, signals=signals)
    if fit and commercial:
        return Decision(score=Score.WARM, points=points, reason="Commercial fit with funding or timing still open or distant",
                        confidence=0.85 if q.budget or q.timeline else 0.78, signals=signals)
    if commercial:
        return Decision(score=Score.COLD, points=points, reason="Purchase interest without an identifiable service",
                        confidence=0.74, signals=signals)
    return Decision(score=Score.COLD, points=points, reason="Insufficient evidence of buying intent",
                    confidence=0.48 if q.need else 0.38, signals=signals)


def open_questions(q: Qualification) -> list[str]:
    fields = [
        (not q.need or q.service == ServiceType.UNKNOWN, "What would you like us to help build?"),
        (not funded(q.budget), "What budget range have you set for this project?"),
        (not q.timeline, "When would you need the first version ready?"),
    ]
    return [question for missing, question in fields if missing][:2]


def private_channel(contact: Contact, inbound_channel: str) -> str | None:
    if inbound_channel == "comment":
        return None
    if inbound_channel in ("dm", "lead_form") and contact.instagram:
        return "instagram_dm"
    if contact.email:
        return "email"
    if contact.phone:
        return "sms"
    return None
