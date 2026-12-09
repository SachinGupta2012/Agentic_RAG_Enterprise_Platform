"""Exact technical details must occur in the evidence attached to their claim."""

import re
import unicodedata
from decimal import Decimal

from app.generation.requirements import terms

# Explicitly named targets constrain procedural and policy claims. Keep the entity
# words in order: sharing "service", a tool, or a numeric value is insufficient.
_TARGET = re.compile(
    r"\b(?:service|deployment|application|cluster|project|example|tutorial)\b", re.I
)
_BOUNDARY = re.compile(
    r"\b(?:a|an|the|this|our|my|internal|company|company's|for|from|in|on|of|"
    r"about|with|does|is|do|can|how|deploy|configure|remove|delete|cleanup|"
    r"explain|manage|inspect|use|and|using|run|what|which|give|me|to)\b",
    re.I,
)
_OPERATIONS = (
    (
        r"\b(?:deploy(?:ing)?|deployment (?:steps|instructions|procedure)|roll out|install)\b",
        r"\b(?:deploy\w*|install\w*|apply|helm|rollout)\b",
    ),
    (
        r"\b(?:retention|retain\w*|how long)\b",
        r"\b(?:retain\w*|retention|expir\w*|keep|kept|purge\w*)\b",
    ),
    (
        r"\b(?:clean[ -]?up|delete|purge|remove)\b",
        r"\b(?:clean[ -]?up|delet\w*|purge\w*|remov\w*|uninstall\w*)\b",
    ),
    (
        r"\b(?:configure|configuration steps|set up)\b",
        r"\b(?:configur\w*|set|enable|apply|parameter|option)\b",
    ),
)


def _words(value: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", value.casefold()))


def applicable_evidence(
    question: str, claim: str, citations: list[tuple[str, str]], *, candidate: bool = False
) -> bool:
    return grounding_rejection(question, claim, citations, candidate=candidate) is None


def grounding_rejection(
    question: str, claim: str, citations: list[tuple[str, str]], *, candidate: bool = False
) -> str | None:
    """Bind an explicitly named subject and requested operation to the same citation."""
    query = _words(question)
    operations = [op for request, op in _OPERATIONS if re.search(request, query)]
    targets = set()
    for private_name in re.finditer(
        r"\b(?:our|internal|private)\s+([a-z0-9]+(?:[-_][a-z0-9]+)+)\b", question, re.I
    ):
        targets.add(re.sub(r"\s+(?:service|deployment|application)$", "", _words(private_name[1])))
    for match in _TARGET.finditer(query):
        name = _BOUNDARY.split(query[: match.start()])[-1].strip()
        if re.search(r"\b(?:managed|controlled|backed|driven|based)$", name) and re.match(
            r"\s+(?:replicas?|instances?|processes?|workers?|resources?)\b", query[match.end() :]
        ):
            continue
        if not name:
            after = re.match(r"\s+(?:named|called)\s+([\w-]+)", query[match.end() :])
            name = after[1] if after else ""
        if name and name not in {"specific", "named", "existing", "new", "private", "running"}:
            targets.add(name)
    if not targets:
        unresolved = operations and re.search(
            r"\b(?:our|my|internal|private) (?:service|application|project|cluster|deployment)\b",
            query,
        )
        if unresolved:
            return "unresolved_private_entity"
        return None if candidate else assertion_rejection(claim, citations)
    comparing = re.search(r"\b(?:compare|contrast|versus|difference)\b", query)
    if comparing:
        mentioned = {t for t in targets if f" {t} " in f" {_words(claim)} "}
        targets = mentioned or targets
    if len(operations) > 1 and not candidate:
        operations = [op for op in operations if re.search(op, claim, re.I)] or operations
    bound = set()
    bound_text: list[str] = []
    prohibition = r"\b(?:do not|must not|never|cannot|can't|don't|mustn't)\b"
    for locator, excerpt in citations:
        supported = set()
        for target in targets:
            names = {target}
            for label, alias in re.findall(
                r"\b([\w-]+)(?:\s+(?:service|application|project))?\s*[\(,]\s*(?:also (?:known|called)(?: as)?|aka)\s+([\w-]+)",
                locator + " " + excerpt,
                re.I,
            ):
                pair = {_words(label), _words(alias)}
                if target in pair:
                    names.update(pair)
            in_locator = any(f" {name} " in f" {_words(locator)} " for name in names)
            lines = [
                s
                for s in re.split(
                    r"(?<=[.!?])\s+|\n+|;\s+|\b(?:whereas|but)\b", excerpt, flags=re.I
                )
                if (
                    any(f" {name} " in f" {_words(s)} " for name in names)
                    or (
                        in_locator
                        and not re.search(
                            r"\b(?:the\s+)?([\w-]+)\s+(?:service|application|cluster)\b", s, re.I
                        )
                    )
                )
                and not re.search(
                    r"\b(?:does not apply|not applicable|not documented|undocumented|unrelated)\b",
                    s,
                    re.I,
                )
                and (
                    candidate
                    or not re.search(prohibition, s, re.I)
                    or re.search(prohibition, claim, re.I)
                )
            ]
            if lines and all(any(re.search(op, s, re.I) for s in lines) for op in operations):
                supported.add(target)
                bound_text.extend(lines)
        if not supported:
            return "entity_or_operation_mismatch"
        bound.update(supported)
    if not bound or (not candidate and not targets <= bound):
        return "missing_entity_evidence"
    return (
        None
        if candidate
        else technical_rejection(claim, " ".join(bound_text))
        or assertion_rejection(claim, citations)
    )


def assertion_rejection(claim: str, citations: list[tuple[str, str]]) -> str | None:
    clauses = re.split(
        r";\s+|\s+(?:whereas|while|and also)\s+|(?<=[.!?])\s+(?=[A-Z])|\s+and\s+(?=(?:the\s+)?[\w-]+\s+(?:is|are|records?|requires?|retains?|returns?|tracks?|limits?|controls?)\b)",
        claim,
    )
    if len(clauses) < 2:
        return None
    for clause in clauses:
        words = terms(clause)
        if len(words) < 2:
            continue
        excerpts = [
            s
            for _, quote in citations
            for s in re.split(r";\s*|(?<=[.!?])\s+|\s+(?:whereas|while)\s+", quote)
        ]
        subject = re.match(
            r"^(?:the\s+)?([\w-]+)\s+(?:is|are|records?|requires?|retains?|returns?|tracks?|limits?|controls?)\b",
            clause.strip(),
            re.I,
        )
        if subject and subject[1].casefold() not in {"it", "this", "that", "they", "which"}:
            named = [s for s in excerpts if terms(subject[1]) <= terms(s)]
            if named:
                excerpts = named
        matches = [(len(words & terms(quote)), quote) for quote in excerpts]
        best = max((n for n, _ in matches), default=0)
        if best == 0 or not any(
            technical_rejection(clause, quote) is None for n, quote in matches if n == best
        ):
            return "unsupported_claim_clause"
    return None


def unsupported_guarantee(claim: str, evidence: str) -> bool:
    """Reject unsupported reliability assertions; not a general entailment checker."""
    concepts = (
        r"\batomic(?:ally|ity)?\b",
        r"\bexactly[- ]once\b",
        r"\b(?:duplicate[- ]free|not duplicated|never duplicated|without duplication|no duplicates?)\b",
        r"\bguarantee(?:s|d)?\b",
    )

    def asserts(text: str, pattern: str) -> bool:
        for clause in re.split(r"[.;]|\bbut\b", text.casefold()):
            for match in re.finditer(pattern, clause):
                prefix = clause[max(0, match.start() - 35) : match.start()]
                if not re.search(r"\b(?:not|cannot|can't|doesn't|no)\s+(?:\w+\s+){0,3}$", prefix):
                    return True
        return False

    return any(asserts(claim, concept) and not asserts(evidence, concept) for concept in concepts)


_DETAIL = re.compile(
    r"(?<!\w)--?[A-Za-z][\w-]*\b|(?<!\w)/(?:[\w.{}:-]+/)+[\w.{}:-]+"
    r"|(?<![\w.-])[+-]?\d+(?:\.\d+)*(?:%|[a-zA-Z]+)?(?!\w)"
    r"|\b[A-Z][A-Z0-9]+(?:_[A-Z0-9]+)+\b"
    r"|\b[a-z][a-zA-Z0-9_]*[A-Z]\w*\b|\b[a-zA-Z_]\w*(?:\.[a-zA-Z_]\w*)+\b"
)
_HTTP = re.compile(r"\b(GET|POST|PATCH|PUT|DELETE|HEAD)\s+(/[^\s,;`]+)", re.I)
_COMMAND = re.compile(r"`([\w.-]+(?:\s+[^\n`]+)+)`")


def normalized(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).replace("\u2011", "-").replace("\u2010", "-")
    return " ".join(text.split())


def technical_rejection(claim: str, quotes: str) -> str | None:
    claim, quotes = normalized(claim), normalized(quotes)
    if unsupported_guarantee(claim, quotes):
        return "unsupported_guarantee"
    # These ordinary prose abbreviations have the same shape as dotted field names.
    cpu_context = bool(re.search(r"\b(?:cpu|millicores?|millicpus?)\b", quotes, re.I))
    backed = {
        "e.g",
        "i.e",
        *(item.rstrip(".") for item in _DETAIL.findall(_quantities(quotes, cpu_context))),
    }
    for detail in _DETAIL.findall(_quantities(claim, cpu_context)):
        if detail.rstrip(".") not in backed:
            if re.match(r"[+-]?\d", detail):
                return "unsupported_quantity"
            return (
                "unsupported_argument"
                if detail.startswith("-")
                else "unsupported_technical_literal"
            )
    for method, path in _HTTP.findall(claim):
        if not re.search(
            r"\b" + method + r"\s+" + re.escape(path.rstrip(".")) + r"(?![\w/-])", quotes, re.I
        ):
            return "unsupported_http_operation"
    commands = _COMMAND.findall(claim)
    for match in re.finditer(r"(?<![\x60\w])kubectl\s+wait\b([^\x60,;.\n]*)", claim):
        commands.append(
            re.split(r"\s+(?:to|until|then|which|where)\b", match[0], maxsplit=1)[0].strip()
        )
    for command in commands:
        if re.match(r"^kubectl\s+wait\b", command) and not _wait_target(command):
            return "missing_command_operand"
        if re.match(r"^kubectl\s+(?:logs|get)\b", command):
            arguments = re.sub(
                r"(?:--(?:namespace|context|container|tail|since)|-[nc])(?:=|\s+)\S+", "", command
            ).split()[2:]
            if not any(not arg.startswith("-") for arg in arguments) and not (
                command.startswith("kubectl logs ")
                and re.search(r"(?:-l|--selector)(?:=|\s+)\S+", command)
            ):
                return "missing_command_operand"
        if re.fullmatch(r"databricks\s+jobs\s+(?:get|delete|run-now)", command):
            return "missing_command_operand"
        occurrences = list(
            re.finditer(r"(?<![\w-])" + re.escape(command) + r"(?=$|[\s.,;`)])", quotes)
        )
        if occurrences and all(
            re.match(r"[ \t]+<[\w.-]+>", quotes[hit.end() :]) for hit in occurrences
        ):
            return "missing_command_operand"
        exact = bool(occurrences)
        if not exact and (
            re.search(r"--?\w|<[^>]+>|[/=]", command)
            or re.match(r"^(?:kubectl|helm|databricks|git|docker)\s+", command)
        ):
            # Read-only examples can use a concrete operand where the answer
            # uses a placeholder. All verbs, flags and argument positions must match.
            if re.match(r"^[\w.-]+\s+(?:get|logs|describe|inspect|show|list)\b", command):
                tokens = re.split(r"(<[a-zA-Z][\w-]*>)", command)
                pattern = "".join(
                    r"(?:<[a-zA-Z][\w-]*>|[a-zA-Z0-9][\w.-]*)"
                    if t.startswith("<")
                    else re.escape(t)
                    for t in tokens
                )
                if len(tokens) > 1 and re.search(
                    r"(?<![\w-])" + pattern + r"(?!\s+--?\w)(?=$|[\s,.;`])", quotes
                ):
                    continue
            return "unsupported_command"
    # A command mention alone cannot support a list of fields it allegedly returns.
    output = re.search(
        r"\b(?:displays?|returns?|shows?|provides?)\s+(?:fields?\s+(?:such as|including)\s+)?([^.;]+)",
        claim,
        re.I,
    )
    if output and ("," in output[1] or " and " in output[1]):
        for item in re.split(r",\s*(?:and\s+)?|\s+and\s+", output[1]):
            words = terms(item) - {"information", "including", "such", "as", "output", "fields"}
            if words and not words & terms(quotes):
                return "unsupported_output_field"
    for clause in re.split(r";\s+|\s+(?:whereas|while|and also)\s+", claim, flags=re.I):
        words = terms(clause)
        if clause != claim and len(words) >= 2 and not words & terms(quotes):
            return "unsupported_claim_clause"
    return None


def _quantities(text: str, cpu: bool) -> str:
    def convert(m: re.Match[str]) -> str:
        n, unit = Decimal(m[1]), m[2].casefold()
        if unit in {
            "m",
            "millicore",
            "millicores",
            "millicpu",
            "cpu core",
            "cpu cores",
            "cores",
            "core",
        }:
            if not cpu:
                return m[0]
            factor, base = (1000 if "core" in unit and "milli" not in unit else 1), "millicpu"
        elif unit in {"s", "second", "seconds", "ms", "millisecond", "milliseconds"}:
            factor, base = (1000 if unit in {"s", "second", "seconds"} else 1), "ms"
        else:
            factor, base = (1024 if unit == "mib" else 1), "kib"
        return format((n * factor).normalize(), "f") + base

    return re.sub(
        r"(?<![\w./-])([+-]?\d+(?:\.\d+)?)\s*(millicores?|millicpu|cpu cores?|cores?|milliseconds?|seconds?|ms|s|MiB|KiB|m)\b",
        convert,
        text,
        flags=re.I,
    )


def _wait_target(command: str) -> bool:
    args = re.sub(
        r"(?:--(?:for|timeout|namespace|selector)|-[nl])(?:=|\s+)\S+", "", command
    ).split()[2:]
    return any(not a.startswith("-") for a in args) or any(
        a.startswith(("--filename=", "--kustomize=")) for a in args
    )
