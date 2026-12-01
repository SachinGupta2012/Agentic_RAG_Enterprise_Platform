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
    """Prefer the existing ticket path unless the request names a document source."""

    ticket = any(re.search(pattern, text, flags=re.I) for pattern in TICKET_SIGNALS)
    document = any(re.search(pattern, text, flags=re.I) for pattern in DOCUMENT_SIGNALS)
    if ticket and document:
        return "both"
    if document:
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
