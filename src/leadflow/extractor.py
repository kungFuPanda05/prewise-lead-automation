from __future__ import annotations

import hashlib
import json
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from pydantic import ValidationError

from .policy import APPROVED_BUDGET, AUTHORITY, SERVICE_WORDS, UNCONFIRMED_BUDGET, Inspection, funded
from .schema import EMAIL, PHONE, Contact, Extraction, Intent, LeadEvent, Qualification, Risk, ServiceType

PROMPTS = Path(__file__).with_name("prompts")
VARIANTS = ("v1", "v2")
BUYING_LANGUAGE = re.compile(
    r"\b(?:want|need|hire|quote|proposal|looking for|could you|can you|would like|build|"
    r"set up|launch|purchase|karwana|chahiye)\b|चाहते|चाहिए", re.I,
)
SENTENCE_BREAK = re.compile(r"(?<=[.!?;।])\s+")
AMOUNT = re.compile(
    r"(?:[₹$€£]|\b(?:INR|USD|EUR|GBP|Rs\.?)\s*)\s*\d[\d,.]*"
    r"(?:\s*(?:k|lakh|lakhs|lac|crore)\b)?"
    r"|\b\d[\d,.]*\s*(?:lakh|lakhs|lac|crore|USD|INR|rupees)\b", re.I,
)
FUNDING_CONTEXT = re.compile(
    r"\b(?:budget|funds|funding|set aside|allocated)\b|\b(?:we|i) have\s*[$₹€£]", re.I,
)
THIRD_PARTY_PRICE = re.compile(
    r"\b(?:invoice|other agency|competitor|quoted us|previously paid|their price)\b", re.I,
)
FIRST_PERSON_AUTHORITY = re.compile(
    r"\b(?:I own|I sign off|I approve|I decide)\b"
    r"|\b(?:I[’']m|I am|main)\s+[^.!?;]{0,42}?\b(?:owner|founder|co-founder|ceo|director)\b", re.I,
)


@dataclass
class Completion:
    text: str
    input_tokens: int = 0
    output_tokens: int = 0


class ModelFailure(Exception):
    pass


class Model(Protocol):
    name: str

    def complete(self, messages: list[dict], schema: dict) -> Completion: ...


def request_completion(url: str, headers: dict, payload: dict, timeout: float) -> dict:
    request = Request(url, headers={"Content-Type": "application/json", **headers},
                      data=json.dumps(payload).encode())
    try:
        with urlopen(request, timeout=timeout) as response:
            return json.load(response)
    except HTTPError as error:
        raise ModelFailure(f"http_{error.code}") from None
    except (TimeoutError, URLError) as error:
        cause = getattr(error, "reason", error)
        reason = "timeout" if isinstance(cause, TimeoutError) else "connection_failure"
        raise ModelFailure(reason) from None
    except ValueError:
        raise ModelFailure("invalid_provider_response") from None


class ChatModel:
    def __init__(self, url: str, name: str, key: str | None = None, timeout: float = 30):
        self.url = url.rstrip("/") + "/chat/completions"
        self.name = name
        self.key = key
        self.timeout = timeout

    def complete(self, messages: list[dict], schema: dict) -> Completion:
        headers = {"Authorization": f"Bearer {self.key}"} if self.key else {}
        payload = {
            "model": self.name,
            "messages": messages,
            "temperature": 0,
            "seed": 27,
            "max_tokens": 560,
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": "qualification", "strict": True, "schema": schema},
            },
        }
        response = request_completion(self.url, headers, payload, self.timeout)
        try:
            usage = response.get("usage") or {}
            content = response["choices"][0]["message"]["content"]
            if not isinstance(content, str):
                raise ValueError("missing text")
            return Completion(content, int(usage.get("prompt_tokens", 0)), int(usage.get("completion_tokens", 0)))
        except (ValueError, KeyError, IndexError, TypeError, AttributeError):
            raise ModelFailure("invalid_provider_response") from None


class GeminiModel:
    def __init__(self, name: str, key: str, timeout: float):
        self.name = name.removeprefix("models/")
        if not re.fullmatch(r"gemini-[a-z0-9.-]+", self.name):
            raise ValueError("LEAD_MODEL must be a Gemini model ID when using GEMINI_API_KEY")
        self.url = f"https://generativelanguage.googleapis.com/v1beta/models/{self.name}:generateContent"
        self.key = key
        self.timeout = timeout

    def complete(self, messages: list[dict], schema: dict) -> Completion:
        payload = {
            "systemInstruction": {"parts": [{"text": message["content"]} for message in messages
                                            if message["role"] == "system"]},
            "contents": [{"role": "model" if message["role"] == "assistant" else "user",
                          "parts": [{"text": message["content"]}]}
                         for message in messages if message["role"] != "system"],
            "generationConfig": {"responseMimeType": "application/json", "responseJsonSchema": schema,
                                 "temperature": 0, "maxOutputTokens": 1200},
        }
        response = request_completion(self.url, {"x-goog-api-key": self.key}, payload, self.timeout)
        try:
            candidate = response["candidates"][0]
            if candidate["finishReason"] != "STOP":
                raise ValueError("incomplete response")
            text = "".join(part["text"] for part in candidate["content"]["parts"] if not part.get("thought"))
            if not text.strip():
                raise ValueError("missing text")
            usage = response.get("usageMetadata", {})
            return Completion(text, int(usage.get("promptTokenCount", 0)),
                              int(usage.get("candidatesTokenCount", 0)) + int(usage.get("thoughtsTokenCount", 0)))
        except (ValueError, KeyError, IndexError, TypeError, AttributeError):
            raise ModelFailure("invalid_provider_response") from None


@dataclass
class Qualified:
    facts: Qualification
    contact: Contact
    risk: Risk
    model: str
    prompt: str
    attempts: list[dict] = field(default_factory=list)
    failed: bool = False


def proven(text: str, span: str | None) -> str | None:
    if span and span.casefold() in text.casefold():
        return span
    return None


def body_contact(text: str, attr: str, span: str | None) -> str | None:
    # A quoted name, forwarded address or number is insufficient as a destination.
    if not span or not re.search(
        r"(?:my (?:email|number|phone)(?: is)?|(?:email|call|reach|contact) me (?:at|on))\s*[:=]?\s*"
        + re.escape(span) + r"(?![\w@+]|\.[\w-])", text, re.I,
    ):
        return None
    try:
        return getattr(Contact.model_validate({attr: span}), attr)
    except ValidationError:
        return None


def budget_evidence(text: str, span: str | None, intent: Intent) -> str | None:
    quoted = proven(text, span)
    candidates = set()
    for sentence in SENTENCE_BREAK.split(text):
        match = re.search(re.escape(quoted), sentence, re.I) if quoted else None
        if THIRD_PARTY_PRICE.search(sentence):
            if match:
                quoted = None
            continue
        qualifier = UNCONFIRMED_BUDGET.search(sentence)
        if qualifier:
            if match:
                left = min(match.start(), qualifier.start())
                right = max(match.end(), qualifier.end())
                return sentence[left:right] if right - left <= 120 else qualifier[0]
            continue
        if intent != Intent.COMMERCIAL:
            continue
        approval = APPROVED_BUDGET.search(sentence)
        if approval:
            candidates.add(approval[0])
        amounts = [item[0].rstrip(".,") for item in AMOUNT.finditer(sentence)]
        if len(amounts) == 1:
            amount = amounts[0]
            standalone = re.fullmatch(re.escape(amount) + r"(?:\s+(?:hai|है))?[.!?।]?", sentence.strip(), re.I)
            if FUNDING_CONTEXT.search(sentence) or standalone:
                candidates.add(amount)
    if funded(quoted):
        return quoted
    if len(candidates) == 1:
        return next(iter(candidates))
    return quoted


def recover_catalog_need(text: str, service: ServiceType, intent_evidence: str) -> str | None:
    for sentence in SENTENCE_BREAK.split(text):
        cue = SERVICE_WORDS[service].search(sentence)
        if cue and (BUYING_LANGUAGE.search(sentence) or intent_evidence.casefold() in sentence.casefold()):
            start = max(0, cue.start() - 55)
            return sentence[start:cue.end() + 45].strip()
    return None


def ground(event: LeadEvent, inspection: Inspection, extraction: Extraction) -> tuple[Qualification, Contact, Risk, bool]:
    text = inspection.text
    need = proven(text, extraction.need)
    service = extraction.service
    intent_evidence = proven(text, extraction.intent_evidence)
    intent = extraction.intent if intent_evidence else Intent.UNCLEAR
    recovered = False
    if service in SERVICE_WORDS and (not need or not SERVICE_WORDS[service].search(need)):
        if intent == Intent.COMMERCIAL and intent_evidence:
            supported = recover_catalog_need(text, service, intent_evidence)
            if supported:
                need = supported
                recovered = True
        if not recovered:
            service = ServiceType.UNKNOWN
    if service == ServiceType.UNKNOWN and intent == Intent.COMMERCIAL and intent_evidence:
        matches = [(category, span) for category in SERVICE_WORDS
                   if (span := recover_catalog_need(text, category, intent_evidence))]
        if len(matches) == 1:
            service, need = matches[0]
            recovered = True
    if not need:
        service = ServiceType.UNKNOWN

    risk = inspection.risk
    if risk == Risk.NONE and proven(text, extraction.risk_evidence):
        # A model-only opt-out suggestion holds outreach for review. Explicit policy
        # detection is required before permanently suppressing the identity.
        risk = Risk.SENSITIVE if extraction.risk == Risk.OPT_OUT else extraction.risk
    authority = proven(text, extraction.decision_maker)
    if intent == Intent.COMMERCIAL and (not authority or not AUTHORITY.search(authority)):
        explicit_role = FIRST_PERSON_AUTHORITY.search(text)
        if explicit_role:
            authority = explicit_role[0]
    facts = Qualification(
        service=service, intent=intent, need=need,
        budget=budget_evidence(text, extraction.budget, intent), timeline=proven(text, extraction.timeline),
        decision_maker=authority,
        company=event.company or proven(text, extraction.company),
        location=event.location or proven(text, extraction.location),
    )
    contact = event.contact.model_copy(update={
        "email": event.contact.email or body_contact(text, "email", proven(text, extraction.email)),
        "phone": event.contact.phone or body_contact(text, "phone", proven(text, extraction.phone)),
    })
    return facts, contact, risk, recovered


def skip_model(event: LeadEvent, inspection: Inspection) -> Qualified:
    contact = event.contact
    if inspection.risk == Risk.OPT_OUT:
        # Suppression must work for an explicitly supplied address even when inference is bypassed.
        identities = {}
        for attr, pattern in (("email", EMAIL), ("phone", PHONE)):
            if getattr(contact, attr) is None:
                for match in pattern.finditer(inspection.text):
                    value = body_contact(inspection.text, attr, match[0])
                    if value:
                        identities[attr] = value
                        break
        contact = contact.model_copy(update=identities)
    return Qualified(Qualification(company=event.company, location=event.location),
                     contact, inspection.risk, "none", "policy")


def model_summary(value: Extraction) -> dict:
    # The free-text spans can contain identifying information. Keep only categories and span presence.
    return {
        "service": value.service, "intent": value.intent, "risk": value.risk,
        "span_fields": sorted(key for key, item in value.model_dump().items()
                              if key not in {"service", "intent", "risk"} and item),
    }


class Extractor:
    def __init__(self, model: Model, version: str = "v2", pause=time.sleep):
        if version not in VARIANTS:
            raise ValueError(f"prompt version must be one of {VARIANTS}")
        self.model = model
        self.version = version
        self.prompt = (PROMPTS / f"{version}.md").read_text(encoding="utf-8").strip()
        self.repair = (PROMPTS / "repair.md").read_text(encoding="utf-8").strip()
        self.schema = Extraction.model_json_schema()
        self.pause = pause

    def qualify(self, event: LeadEvent, inspection: Inspection) -> Qualified:
        if inspection.risk in {Risk.OPT_OUT, Risk.SENSITIVE} or not inspection.text:
            return skip_model(event, inspection)
        attempts = []
        repair = False
        for number in range(1, 4):
            entry = {"attempt": number, "repair_prompt": repair}
            try:
                system = self.prompt + ("\n\n" + self.repair if repair else "")
                completion = self.model.complete([
                    {"role": "system", "content": system},
                    {"role": "user", "content": json.dumps({"message": inspection.text}, ensure_ascii=False)},
                ], self.schema)
                entry.update(
                    input_tokens=completion.input_tokens, output_tokens=completion.output_tokens,
                    response_sha256=hashlib.sha256(completion.text.encode()).hexdigest(),
                )
                raw = completion.text.strip()
                fenced = re.fullmatch(r"```(?:json)?\s*([\s\S]*?)\s*```", raw, re.I)
                entry["unwrapped_json_fence"] = bool(fenced)
                value = Extraction.model_validate_json(fenced[1] if fenced else raw)
                facts, contact, risk, recovered = ground(event, inspection, value)
                entry.update(outcome="valid", output=model_summary(value), catalog_span_recovered=recovered,
                             budget_span_recovered=bool(facts.budget and facts.budget != proven(inspection.text, value.budget)))
                attempts.append(entry)
                return Qualified(facts, contact, risk, self.model.name, self.version, attempts)
            except ValidationError as error:
                entry.update(outcome="invalid_schema",
                             validation_types=sorted({item["type"] for item in error.errors(include_input=False)}))
                repair = True
            except ModelFailure as error:
                entry["outcome"] = str(error)
                repair = repair or str(error) == "invalid_provider_response"
            attempts.append(entry)
            if number < 3:
                self.pause(0.20 * 2 ** (number - 1))
        fallback = skip_model(event, inspection)
        return Qualified(fallback.facts, fallback.contact, fallback.risk,
                         self.model.name, self.version, attempts, failed=True)
