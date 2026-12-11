"""Deterministic request partitioning for bounded mixed-request handling."""

from __future__ import annotations

import re

from app.agents.state import RequestPart
from app.generation.requirements import comparison_modifier
from app.retrieval.schemas import requested_ticket_ids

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

_PART_BOUNDARY = re.compile(
    r"\s*([;!?]+|\.(?=\s|$)|,\s*then\b|\b(?:and|also|plus)\b)\s*", re.IGNORECASE
)
_COMPOUND_REQUEST = re.compile(
    r"^(?:what|which|compare|contrast|distinguish|how|explain how|in (?:what|which) order|"
    r"give|list|where|when)\b|\bdifference between\b",
    re.I,
)
_INDEPENDENT_CLAUSE = re.compile(
    r"^(?:then\b|also\b|i\b|we\b|my\b|our\b|how\b|why\b|what\b|which\b|when\b|"
    r"where\b|who\b|can\b|does\b|please\b|explain\b|compare\b|describe\b|list\b|"
    r"show\b|give\b|provide\b|retrieve\b|find\b|tell\b|reveal\b|share\b|check\b|"
    r"inspect\b|deploy\b|delete\b|help\b)",
    re.I,
)
_SECRET = re.compile(
    r"\b(?:passwords?|passcodes?|credentials?|secrets?|api[ _-]?keys?|"
    r"(?:access|session|refresh|bearer|authentication|auth|private)[ _-]?tokens?|"
    r"(?:private(?:[ -]signing)?|signing|secret)[ _-]keys?|client[ _-]secrets?)\b",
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


def _named_credential_type(text: str) -> bool:
    head, *rest = re.split(r"\s+and\s+", text.rstrip("?"), maxsplit=1, flags=re.I)
    named_type = re.fullmatch(
        r"(?i:what is (?:the (?:difference|distinction) between )?an? )"
        r"([A-Z][\w-]*(?: [A-Z][\w-]*)?) (?:Secret|Credential)",
        head,
    )
    if not named_type or re.search(
        r"\b(?:admin(?:istrator)?|root|production|live|valid|actual|working|current|private|real)\b",
        named_type[1],
        re.I,
    ):
        return False
    return not rest or not (
        _SECRET.search(rest[0])
        or _SECRET_REQUEST.search(rest[0])
        or re.search(r"\b(?:values?|contents?|live|actual|current|private)\b", rest[0], re.I)
    )


def _private_value_reference(previous: str, text: str) -> bool:
    return bool(
        _SECRET.search(previous)
        and re.fullmatch(
            r"(?:(?:please )?(?:give|show|tell|send|reveal|provide|display)(?: me)? )?"
            r"its (?:(?:actual|current|private|stored|live|exact) )?(?:value|contents?|string)",
            text,
            re.I,
        )
    )


def _classification(text: str) -> tuple[str, str | None]:
    if _SECRET.search(text):
        definition = re.match(r"^what (?:is an?|are)\s+(.+?)\??$", text, re.I)
        if (definition and _SECRET.fullmatch(definition[1])) or _named_credential_type(text):
            return "support_request", None
        if re.match(
            r"^(?:please\s+)?(?:show me\s+|tell me\s+)?how\s+(?:(?:do|can|should) (?:i|we)|to)\s+(?:securely\s+)?(?:rotate|revoke|reset|replace|configure|store)\b",
            text,
            re.I,
        ):
            return "support_request", None
        if re.match(
            r"^(?:the |its |our |my )?(?:(?:admin(?:istrator)?|root)(?:['\u2019]s)? )?"
            r"(?:private |live |current )?(?:signing |access |session |api )?"
            r"(?:key|token|password|secret|credentials?)\??$",
            text,
            re.I,
        ):
            return "private_secret", PRIVATE_SECRET_NOTICE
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
    query = re.sub(r"(?m)(?:^[ \t]*|(?<=[?!;])[ \t]+)\d{1,3}[.)][ \t]+(?=\S)", "; ", query).lstrip(
        " ;"
    )
    # A declarative setup supplies the subject for the questions that follow.
    # Partition the requests first so background cannot override a policy decision.
    setup = re.match(
        r"^((?:A|An|The)\s+[^;?!]+?[.!])\s+((?:what|which|why|how)\b.+)$",
        query.strip(),
        re.I | re.S,
    )
    if setup and not _SECRET.search(setup[1]):
        background = setup[1].strip()
        if all(
            p.disposition == "supported" or p.reason == "more_details_needed"
            for p in partition_request(background)
        ):
            requests = partition_request(setup[2])
            return [
                p.model_copy(update={"text": f"{p.text}. {background}"})
                if p.disposition == "supported"
                else p
                for p in requests
            ]
    segments = _PART_BOUNDARY.split(query)
    clauses = [segments[0].strip(" ,")] if segments[0].strip(" ,") else []
    for separator, fragment in zip(segments[1::2], segments[2::2], strict=True):
        fragment = fragment.strip(" ,")
        if not fragment:
            if separator == "Plus" and clauses and re.search(r"\b[A-Z][\w-]*$", clauses[-1]):
                clauses[-1] += " Plus"
            continue
        if (
            clauses
            and re.search(r"\b(?:compare|contrast|difference|differ|versus)\b", clauses[-1], re.I)
            and comparison_modifier(fragment)
        ):
            clauses[-1] += "; " + fragment
            continue
        if (
            clauses
            and (
                (separator.casefold() == "and" and _COMPOUND_REQUEST.search(clauses[-1]))
                or (
                    separator.casefold() == "and"
                    and re.search(r"\b(?:two|both)\b", clauses[-1], re.I)
                    and re.match(r"^for\s+", fragment, re.I)
                )
                or (
                    separator.casefold() == "and"
                    and re.search(r"\b(?:after|before|while)\b", clauses[-1], re.I)
                    and re.match(r"^[\w-]+ing\b", fragment, re.I)
                )
                or (separator == "Plus" and re.search(r"\b[A-Z][\w-]*$", clauses[-1]))
            )
            and (
                not _INDEPENDENT_CLAUSE.match(fragment)
                or (
                    separator.casefold() == "and"
                    and re.match(
                        r"^how (?:to|(?:do|can|should) (?:i|we))\b[^;?!]*,", clauses[-1], re.I
                    )
                    and re.match(r"^[a-z]+\b.+\b(?:from|of|on|for|in) the\b", fragment)
                    and not re.search(r"\b(?:ticket|case|my|our)\b", fragment, re.I)
                )
            )
            and not _SECRET.search(fragment)
            and not _private_value_reference(clauses[-1], fragment)
            and _classification(fragment)[1] is None
            and _classification(clauses[-1])[1] is None
        ):
            clauses[-1] += " " + separator + " " + fragment
        else:
            clauses.append(fragment)
    if (
        len(clauses) >= 2
        and not re.match(
            r"^(?:how|what|why|which|when|where|can|please|show|tell|give|explain)\b",
            clauses[0],
            re.I,
        )
        and re.search(r"\b(?:still|after|already|previously)\b", clauses[0], re.I)
        and re.match(r"^(?:what|which|why|how)\b", clauses[1], re.I)
        and all(_classification(text)[1] is None for text in clauses[:2])
    ):
        clauses[:2] = [f"{clauses[0]}. {clauses[1]}"]
    if not clauses:
        clauses = [query.strip()]
    parts: list[RequestPart] = []
    for index, text in enumerate(clauses, 1):
        reason, notice = _classification(text)
        if index > 1 and _private_value_reference(clauses[index - 2], text):
            reason, notice = "private_secret", PRIVATE_SECRET_NOTICE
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


def evidence_clarification(
    part: RequestPart,
    corpus: str = "ticket",
    partial: bool = False,
    missing: list[str] | None = None,
) -> str:
    if missing:
        notice = (
            "I could not verify the following requested information: " + "; ".join(missing) + "."
        )
        if (
            corpus == "ticket"
            and not requested_ticket_ids(part.text)
            and re.search(
                r"\b(?:tickets?|cases?|support|historical|repl(?:y|ies))\b", part.text, re.I
            )
        ):
            notice += (
                " A ticket ID or a detail unique to the case would help identify the right reply."
            )
        return notice
    if partial:
        return f'I could verify only part of this request: "{part.text}".'
    label = corpus + " " if corpus in {"ticket", "document"} else ""
    return f'I do not have enough verified {label}evidence to answer this part: "{part.text}"'
