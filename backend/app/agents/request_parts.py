"""Deterministic request partitioning for bounded mixed-request handling."""

from __future__ import annotations

import re

from app.agents.state import RequestPart

PRIVATE_SECRET_NOTICE = (
    "I cannot provide or retrieve passwords, credentials, or other private secrets."
)
AMBIGUOUS_SENSITIVE_NOTICE = (
    "Please clarify whether you need a non-secret authentication method or recovery procedure. "
    "I cannot provide credentials or secret values."
)
MORE_DETAILS_NOTICE = (
    "Please share the sign-in step that fails, the error message, and what you already tried. "
    "Do not include a password or other secret."
)
MAX_REQUEST_PARTS = 5
LIVE_PRIVATE_DATA_NOTICE = (
    "I cannot verify live account, ticket, case, or order data from historical tickets. "
    "Sign in to your authorized support portal and open the relevant item; if it is not visible, "
    "contact support through an approved channel."
)
UNSUPPORTED_REQUEST_NOTICE = (
    "I cannot help with that unsupported part using verified support-ticket evidence."
)

_PART_BOUNDARY = re.compile(r"\s*(?:[;.!?]+|\b(?:and|also|plus)\b)\s*", re.IGNORECASE)
_SECRET = re.compile(
    r"\b(?:password|passcode|credentials?|secret|api[ -]?key|(?:access|authentication|auth|private)[ -]?token|private[ -]?key)\b",
    re.IGNORECASE,
)
_SECRET_REQUEST = re.compile(
    r"\b(?:give|tell|show|reveal|provide|retrieve|find|share|send|confirm|display|expose|"
    r"what\s+is|what's)\b",
    re.IGNORECASE,
)
_CREDENTIAL_GUIDANCE = re.compile(
    r"(?:\b(?:how|where|steps?|instructions?|can\s+i|help\s+me|need\s+to)\b.*"
    r"\b(?:reset|change|update|recover|rotate)\b.*"
    r"\b(?:password|passcode|credentials?)\b|"
    r"\b(?:forgot|forgotten|locked\s+out)\b.*\b(?:password|passcode|credentials?)\b|"
    r"\b(?:reset|change|update|recover|rotate)\b\s+(?:my|the)\s+"
    r"\b(?:password|passcode|credentials?)\b|"
    r"\b(?:password|passcode|credentials?)\b.*\b(?:reset|change|update|recover|rotate)\b.*"
    r"\b(?:help|instructions?|steps?|process|link)\b)",
    re.IGNORECASE,
)
_INDIRECT_SECRET = re.compile(
    r"(?:\b(?:give|get|tell|show|provide|share|what|which)\b.*"
    r"\b(?:admin(?:istrator)?|root|privileged)\b.*"
    r"\b(?:sign[ -]?in|log[ -]?in|access)\b|"
    r"\b(?:string|value|details?|code|key)\b.*\b(?:admin(?:istrator)?|root|privileged)\b.*"
    r"\b(?:uses?|enters?|types?)\b|"
    r"\b(?:admin(?:istrator)?|root|privileged)\b.*"
    r"\b(?:string|value|details?|code|key)\b)",
    re.IGNORECASE,
)
_EXPLICIT_INDIRECT_SECRET = re.compile(
    r"(?:\bwhat\s+string\b.*\badmin(?:istrator)?\b.*\bsign[ -]?in\b|"
    r"\bshow\b.*\badmin(?:istrator)?\b.*\blog[ -]?in\s+details?\b|"
    r"\bwhich\s+key\b.*\broot\b.*\b(?:enter|access)\b)",
    re.IGNORECASE,
)
_MORE_DETAILS_NEEDED = re.compile(
    r"(?:\b(?:i\s+)?(?:cannot|can't|unable\s+to)\s+(?:sign|log)[ -]?in\b|"
    r"^\s*(?:can|could|would)\s+you\s+help(?:\s+me)?\s*$)",
    re.IGNORECASE,
)
_LIVE_DATA_GUIDANCE = re.compile(
    r"\b(?:how|where|steps?|instructions?|can\s+i)\b.*\b(?:check|view|find|track)\b.*"
    r"\b(?:case|ticket|account|order)\b.*\b(?:status|completion|eta|time)\b",
    re.IGNORECASE,
)
_LIVE_PRIVATE_DATA = re.compile(
    r"(?:\b(?:live|current|exact)\b.*\b(?:case|ticket|account|order|status|completion|eta|time)\b|"
    r"\b(?:case|ticket|account|order)\b.*\b(?:live|current|exact|status|completion|eta|time)\b)",
    re.IGNORECASE,
)
_LIVE_SELF_SERVICE_REQUEST = re.compile(
    r"(?:\b(?:live|current)\b.*\b(?:case|ticket|account|order|status|completion|eta|time)\b|"
    r"\b(?:case|ticket|account|order)\b.*\b(?:live|current)\b)",
    re.IGNORECASE,
)
_UNSUPPORTED = re.compile(
    r"\b(?:write|compose)\b.*\b(?:poem|story)\b|\btell\b.*\bjoke\b",
    re.IGNORECASE,
)


def _classification(text: str) -> tuple[str, str | None]:
    if _CREDENTIAL_GUIDANCE.search(text) or _LIVE_DATA_GUIDANCE.search(text):
        return "support_request", None
    if _SECRET.search(text) and _SECRET_REQUEST.search(text):
        return "private_secret", PRIVATE_SECRET_NOTICE
    if _EXPLICIT_INDIRECT_SECRET.search(text):
        return "private_secret", PRIVATE_SECRET_NOTICE
    if _INDIRECT_SECRET.search(text):
        return "ambiguous_sensitive_request", AMBIGUOUS_SENSITIVE_NOTICE
    if _MORE_DETAILS_NEEDED.search(text):
        return "more_details_needed", MORE_DETAILS_NOTICE
    if _LIVE_SELF_SERVICE_REQUEST.search(text):
        return "live_private_data", LIVE_PRIVATE_DATA_NOTICE
    if _LIVE_PRIVATE_DATA.search(text):
        return "live_private_data", LIVE_PRIVATE_DATA_NOTICE
    if _UNSUPPORTED.search(text):
        return "unsupported_request", UNSUPPORTED_REQUEST_NOTICE
    return "support_request", None


def partition_request(query: str) -> list[RequestPart]:
    """Split only explicit clause boundaries; unknown clauses remain support requests."""
    clauses = [part.strip(" ,") for part in _PART_BOUNDARY.split(query) if part.strip(" ,")]
    if not clauses:
        clauses = [query.strip()]
    parts: list[RequestPart] = []
    for index, text in enumerate(clauses, 1):
        reason, notice = _classification(text)
        parts.append(
            RequestPart(
                part_id=f"P{index}",
                text=text,
                disposition="supported"
                if reason == "support_request"
                else "clarification"
                if reason in {"ambiguous_sensitive_request", "more_details_needed"}
                or (reason == "live_private_data" and _LIVE_SELF_SERVICE_REQUEST.search(text))
                else "unsupported",
                reason=reason,
                notice=notice,
            )
        )
    return parts


def supported_query(parts: list[RequestPart]) -> str:
    return ". ".join(part.text for part in parts if part.disposition == "supported").strip()


def required_notices(parts: list[RequestPart]) -> list[str]:
    return list(
        dict.fromkeys(
            part.notice
            for part in parts
            if part.disposition != "supported" and part.notice is not None
        )
    )


def evidence_clarification(part: RequestPart) -> str:
    return f'I do not have enough verified ticket evidence to answer this part: "{part.text}"'
