"""Deterministic ticket/document routing without an extra LLM call."""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Literal

from app.agents.state import RequestPart

RetrievalTarget = Literal["ticket", "document", "both"]

TICKET_SIGNALS = (
    r"\b(?:support\s+)?ticket(?:\s*(?:id|number|#))?\b",
    r"\bcase(?:\s*(?:id|number|#))?\b",
    r"\bcustomer (?:said|reported|asked|complained)\b",
    r"\bagent (?:said|replied|responded|recommended)\b",
    r"\bhistorical (?:ticket|case|response)\b",
)
DOCUMENT_SIGNALS = (
    r"\bmanual\b",
    r"\bpolic(?:y|ies)\b",
    r"\brunbook\b",
    r"\bhandbook\b",
    r"\bdocumentation\b",
    r"\bdocument\b",
    r"\bguide\b",
    r"\bsection\s+[\w.-]+\b",
    r"\bpage\s+\d+\b",
    r"\bslide\s+\d+\b",
    r"\b(?:pdf|docx|pptx|html|txt)\b",
)


def classify_retrieval_target(text: str) -> RetrievalTarget:
    """Route explicit source requests first, then distinguish reference questions from incidents."""

    ticket = any(re.search(pattern, text, flags=re.I) for pattern in TICKET_SIGNALS)
    document = any(re.search(pattern, text, flags=re.I) for pattern in DOCUMENT_SIGNALS)
    if ticket and document:
        return "both"
    if document:
        return "document"
    if ticket:
        return "ticket"
    if re.match(
        r"^(?:how (?:can|do|should) (?:i|we)|how to) (?:verify|validate|test|monitor|inspect|follow|measure|demonstrate)\b",
        text,
        re.I,
    ) and not re.search(r"\b(?:my|our) (?:account|order|payment|incident)\b", text, re.I):
        return "document"
    if re.search(r"\b(?:service|application|deployment|project)\b", text, re.I) and re.search(
        r"\b(?:deploy|configure|installation|retention|retain|clean up|delete)\b", text, re.I
    ):
        return "document"
    if re.match(r"\s*how do (?!i\b|we\b|you\b|my\b|our\b)\w+", text, re.I):
        return "document"
    # General reference questions differ from personal incidents ("my account",
    # "I cannot sign in"). Use linguistic and identifier shapes across domains.
    personal = re.search(r"\b(?:my|our|mine|i (?:can't|cannot|couldn't|lost))\b", text, re.I)
    conceptual = re.match(
        r"\s*(?:compare|contrast|describe|explain|why (?:does|did|can)|"
        r"(?:what|which)\b.{0,70}?\b(?:is|are|can|does|do)|how (?:does|do .+ differ))\b",
        text,
        re.I,
    )
    technical = re.search(r"\b(?:[A-Z]{2,}|[a-z]+[-_.][a-z]+|[a-z]+[A-Z]\w+)\b", text)
    named_procedure = re.search(r"\b(?:[A-Z][a-z]{2,}|[A-Z]{2,})\b", text.strip().partition(" ")[2])
    procedural = re.match(
        r"\s*(?:how|what|which|why|does|can|give|show|list|describe|compare|explain)\b", text, re.I
    )
    if not personal and (conceptual or (procedural and (technical or named_procedure))):
        return "document"
    return "ticket"


def route_request_parts(
    parts: Sequence[RequestPart],
) -> tuple[RetrievalTarget, dict[str, RetrievalTarget]]:
    """Route only supported parts and combine mixed source requirements once."""

    part_targets = {
        part.part_id: classify_retrieval_target(part.text)
        for part in parts
        if part.disposition == "supported"
    }
    targets = set(part_targets.values())
    combined: RetrievalTarget
    if "both" in targets or {"ticket", "document"}.issubset(targets):
        combined = "both"
    elif "document" in targets:
        combined = "document"
    else:
        combined = "ticket"
    return combined, part_targets
