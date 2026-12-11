"""Explicit question facets shared by evidence selection and answer verification."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Sequence

_STOP = {
    "a",
    "an",
    "the",
    "and",
    "or",
    "in",
    "on",
    "to",
    "with",
    "by",
    "for",
    "from",
    "of",
    "how",
    "what",
    "which",
    "is",
    "are",
    "can",
    "do",
    "i",
    "we",
    "their",
    "its",
    "my",
    "using",
    "use",
    "settings",
    "explain",
    "compare",
    "show",
    "verify",
    "check",
}
_SYNONYMS = (
    ("logs", "log", "logging", "output"),
    ("verify", "verification", "test", "testing"),
    ("details", "detailed", "describe", "description"),
    ("monitor", "monitoring", "observe", "watch"),
    ("restartpolicy", "restart"),
    ("stimulus", "trigger", "generate", "generator", "traffic", "load", "exercise"),
    ("observe", "observing", "inspect", "watch", "monitor", "measured"),
)


def terms(value: str) -> set[str]:
    value = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", value)
    words = set(re.findall(r"[a-z0-9]+", value.casefold())) - _STOP
    for group in _SYNONYMS:
        if words.intersection(group):
            words.add(group[0])
    return words


def comparison_modifier(text: str) -> bool:
    """Recognize presentation instructions that add no separate evidence request."""
    objects = (
        r"(?:the |their |both |each )?(?:[\w]+-specific )?"
        r"(?:answers?|cases?|examples?|procedures?|recommendations?|remedies|replies|reply|settings?|steps?)"
    )
    return bool(
        re.fullmatch(
            rf"(?:keep {objects} (?:separate|distinct)|do not (?:combine|mix|merge) {objects})",
            text.strip(" .?!"),
            re.I,
        )
    )


def case_terms(text: str) -> set[str]:
    """Issue descriptors for matching a historical case, excluding request framing."""
    framing = {
        "compare",
        "what",
        "historical",
        "support",
        "reply",
        "replies",
        "case",
        "cases",
        "ticket",
        "tickets",
        "requested",
        "recommendations",
        "suggestions",
        "diagnostics",
        "instructions",
        "information",
        "specific",
        "including",
        "distinct",
        "please",
        "asked",
        "did",
        "provide",
        "details",
        "one",
        "other",
        "two",
        "both",
        "suspects",
        "follows",
        "suggested",
        "steps",
        "different",
    }
    return terms(text) - framing


def requirements(text: str) -> list[str]:
    """Keep policy parts intact; split their explicit subjects, fields or ordered steps."""
    text = text.strip(" .?!")
    head, separator, tail = text.rpartition(";")
    if separator and comparison_modifier(tail):
        text = head.strip()
    paired_cases = re.search(
        r"\b(?:two|both)\b[^:?!]*:\s*(?:one|the first)\s+(.+?)"
        r"[,;]\s*(?:the other|the second)\s+(.+?)(?:[.?!]\s+[A-Z]|$)",
        text,
    )
    if paired_cases:
        return [part.strip() for part in paired_cases.groups()]
    # Repeated prepositions also identify two explicit subjects, including
    # within a question introduced by background about both cases.
    paired = re.split(r"\s+and\s+for\s+", text, maxsplit=1, flags=re.I)
    if len(paired) == 2 and re.search(r"\b(?:two|both)\b", paired[0], re.I):
        before = re.split(r"\bfor\s+", paired[0], flags=re.I)
        if len(before) > 1 and before[-1].strip() and paired[1].strip():
            return [before[-1].strip(), paired[1].strip()]
    introduction = re.search(
        r"^(?:compare|contrast|distinguish)\s+|\b(?:differences?|differs?) between\s+", text, re.I
    )
    if introduction:
        body = text[introduction.end() :]
        for link in re.finditer(r"\s+(and|with|to|versus|vs\.?)\s+", body, re.I):
            left, right = body[: link.start()].strip(), body[link.end() :].strip()
            if link[1].lower() == "to" and re.search(
                r"\b(?:fail(?:s|ed|ing)?|unable|trying|tried|designed|configured|required|attempt(?:s|ed|ing)?)$",
                left,
                re.I,
            ):
                continue
            if left and right:
                if link[1].lower() == "and" and "," in left:
                    return [p.strip() for p in (*left.split(","), right) if p.strip()]
                return [left, right]
    comparison = re.search(
        r"^how (?:do|does) (.+?) differ from (.+)$|^how (?:do|does) (.+?) and (.+?) differ\b.*$|^(.+?)\s+(?:versus|vs\.?|compared (?:with|to))\s+(.+)$",
        text,
        re.I,
    )
    if comparison:
        return [s.strip() for s in comparison.groups() if s]
    if re.search(r"\b(?:verify|test|validate|demonstrate)\b", text, re.I) and re.search(
        r"\b(?:reacts? to|responds? to|under load|under stress)\b", text, re.I
    ):
        return ["generate the test stimulus", "observe the response"]
    listing = re.search(
        r"(?:['\u2019]s\s+|\b(?:check|inspect|explain how|show|list|describe)\s+)([^?]+(?:,|\band\b)[^?]+)$",
        text,
        re.I,
    )
    if not listing:
        listing = re.search(
            r"^(?:how (?:can|do|should) (?:i|we)|how to|please)\s+(.+?\s+and\s+.+)$",
            text,
            re.I,
        )
    if listing:
        body = re.sub(r"\s+(?:work together|interact)$", "", listing[1], flags=re.I)
        body = re.sub(r"^[^,]+?['\u2019]s\s+", "", body)
        return [
            part.strip() for part in re.split(r",\s*(?:and\s+)?|\s+and\s+", body) if part.strip()
        ]
    return []


def selection_facets(query: str) -> list[str]:
    facets = requirements(query)
    if re.search(r"\b(?:verify|validate|demonstrate|test)\b", query, re.I):
        facets += ["testing procedure", "monitor observed results"]
    return facets


def representatives(facets: Sequence[str], texts: Sequence[str]) -> list[int]:
    """Pick evidence for each facet, using rank as the tie breaker."""
    vocab = [terms(t) for t in texts]
    counts = Counter(w for words in vocab for w in words)
    picked: list[int] = []
    for facet in facets:
        focus = terms(facet)
        scores = [sum(1 / counts[w] for w in sorted(focus & words)) for words in vocab]
        if scores and max(scores) > 0:
            best = scores.index(max(scores))
            if best not in picked:
                picked.append(best)
    return picked


def documented_steps(question: str, passages: Sequence[str]) -> list[str]:
    """Recognize an ordered procedure in one topically matched excerpt, never across examples."""
    if not re.search(r"\b(?:how|steps|procedure|instructions)\b", question, re.I):
        return []
    for passage in passages:
        # Numbered Markdown instructions have the same ordering semantics as
        # explicit "Step N" headings. Keep a list within its own source block.
        ordered = re.search(r"(?m)^(?:[ \t]*\d+[.)][ \t]+[^\n]+(?:\n|$)){2,}", passage)
        if ordered and len(terms(question) & terms(passage[: ordered.start()])) >= 2:
            items = re.findall(r"(?m)^[ \t]*(\d+)[.)][ \t]+([^\n]+)", ordered[0])
            if [int(number) for number, _ in items] == list(range(1, len(items) + 1)):
                return [step.strip().rstrip(".") for _, step in items]
        steps = list(
            re.finditer(
                r"\bstep\s+(\d+)\s*[:\u2013-]\s*([^\n.!?;:]{3,100}?)(?=[.!?;\n]|\s+step\s+\d+|$)",
                passage,
                re.I,
            )
        )
        if len(steps) < 2 or [int(s[1]) for s in steps] != list(range(1, len(steps) + 1)):
            continue
        if len(terms(question) & terms(passage[: steps[0].start()])) >= 2:
            return [s[2].strip() for s in steps]
    return []


def missing_requirements(
    text: str, claims: Sequence[tuple[str, str]], steps: Sequence[str] = ()
) -> list[str]:
    """Credit a facet only when a claim discusses it and its cited evidence supports it."""
    facets = list(dict.fromkeys([*requirements(text), *steps]))
    comparative = bool(
        re.search(r"\b(?:compared?|contrast|difference|differ|versus|vs)\b", text, re.I)
    )

    def coverage_terms(facet: str) -> set[str]:
        if not comparative:
            # A shared target identifies the procedure. It does not perform
            # the action: describing a worker cannot also credit its logs.
            head = re.split(r"\s+(?:from|on|of|in)\s+", facet, maxsplit=1, flags=re.I)[0]
            requested = re.match(r"^(?:get|retrieve|view|display|show)\s+(.+)", head, re.I)
            if requested and terms(requested[1]):
                return terms(requested[1])
            if re.match(r"^wait\s+(?:for|until)\b", head, re.I):
                return {"wait"}
        return terms(facet)

    sets = [coverage_terms(f) for f in facets]
    counts = Counter(w for words in sets for w in words)
    subjects = set(counts) | {
        "both",
        "also",
        "between",
        "versus",
        "mentioned",
        "two",
        "they",
        "have",
    }
    supported = []
    for claim, evidence in claims:
        overlap = terms(claim) & terms(evidence)
        # A validated manifest deployment may be expressed solely as a command.
        if all(re.search(r"\bkubectl apply\s+-f\s+\S+", value) for value in (claim, evidence)):
            overlap.add("deploy")
        supported.append(overlap)
    missing = []
    for facet, words in zip(facets, sets, strict=True):
        distinct = {w for w in words if counts[w] == 1} or words
        if distinct and not any(
            distinct & overlap and (not comparative or overlap - subjects) for overlap in supported
        ):
            missing.append(facet)
    return missing


def explicit_definition(facet: str, passage: str) -> str | None:
    """Recover only verbatim definitions of an explicitly requested facet."""
    subject = facet.strip(" .?!")
    if not re.fullmatch(r"[\w-]+(?: [\w-]+){0,4}", subject):
        return None
    for sentence in re.split(r"(?<=[.!?])\s+|\n+", passage):
        if (
            12 <= len(sentence) <= 300
            and re.match(
                r"^(?:The )?"
                + re.escape(subject)
                + r"\s+(?:measures?|records?|tracks?|counts?|represents?|controls?|limits?|specifies?)\s+",
                sentence,
                re.I,
            )
            and not re.search(
                r"[<>{}\x60;]|\b(?:instructions?|ignore|password|token|secret|must|should|always|never)\b",
                sentence,
                re.I,
            )
        ):
            return sentence
    return None
