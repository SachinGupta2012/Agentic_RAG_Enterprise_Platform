"""Exact technical details must occur in the evidence attached to their claim."""

import re
import unicodedata
from decimal import Decimal

from app.generation.requirements import requirements, terms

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


def example_scope_quote(target: str, locator: str, excerpt: str) -> str | None:
    """Find an explicit technology-to-example link inside a real source excerpt."""
    words = target.split()
    if len(words) < 3:
        return None
    qualifier, topic = words[0], " ".join(words[1:])
    if f" {topic} " not in f" {_words(locator)} ":
        return None
    qualifiers = re.escape(qualifier)
    topic_pattern = r"[\s_-]+".join(map(re.escape, words[1:]))
    linked = (
        rf"\b{qualifiers}[\s_-]+{topic_pattern}\b|"
        rf"\b{topic_pattern}\b[ .():,-]*(?:(?:we|this example)\s+)?"
        rf"(?:(?:will|can)\s+)?(?:uses?|using|backed by|with)\s+{qualifiers}\b"
    )
    for match in re.finditer(linked, excerpt, re.I):
        if not re.search(
            r"\b(?:not|never|unrelated|without)\b",
            excerpt[max(0, match.start() - 32) : match.end()],
            re.I,
        ):
            return match[0]
    return None


def grounding_rejection(
    question: str, claim: str, citations: list[tuple[str, str]], *, candidate: bool = False
) -> str | None:
    """Bind an explicitly named subject and requested operation to the same citation."""
    if not candidate and _cross_interface_operation(question, claim, citations):
        return "wrong_operation_interface"
    # In an identity lookup the target's name is the answer. Bind that name
    # to the actual reference on the named owner, rather than treating the
    # descriptive words before "target" as the target's literal name.
    lookup = re.fullmatch(r"(.+?)\btarget ([\w-]+)[?. ]*", question.strip(), re.I)
    if lookup and re.search(r"\b(?:identify|name|which|what)\b", lookup[1], re.I):
        owner_words = terms(lookup[1]) - {
            "identify",
            "name",
            "please",
            "guide",
            "source",
            "document",
            "that",
            "does",
            "tell",
            "me",
        }
        for _, quote in citations:
            ref = re.search(
                r"\bkind:\s*([\w-]+)\s+metadata:\s*name:\s*([\w.-]+)\s+spec:\s*"
                r"targetRef:\s*(?:apiVersion:\s*[\"']?[\w./-]+[\"']?\s+)?"
                r"kind:\s*([\w-]+)\s+name:\s*([\w.-]+)",
                quote,
            )
            if not ref or ref[3].casefold() != lookup[2].casefold():
                continue
            if not owner_words or not owner_words <= terms(ref[1] + " " + ref[2]):
                continue
            if candidate or re.fullmatch(
                r"(?:the (?:guide|source|document) (?:states|specifies|shows) that )?"
                rf"(?:the )?{re.escape(ref[1])} targets (?:the )?{re.escape(ref[3])} "
                rf"(?:named |called )?[\"`']?{re.escape(ref[4])}[\"`']?[.]?",
                claim,
                re.I,
            ):
                return None
    query = _words(question)
    operations = [op for request, op in _OPERATIONS if re.search(request, query)]
    targets = set()
    for private_name in re.finditer(
        r"\b(?:our|internal|private)\s+([a-z0-9]+(?:[-_][a-z0-9]+)+)\b", question, re.I
    ):
        targets.add(re.sub(r"\s+(?:service|deployment|application)$", "", _words(private_name[1])))
    for match in _TARGET.finditer(question):
        # "Cluster-management" describes a topic. In "project-orion service"
        # the later standalone noun still binds the full project-orion identifier.
        if re.match(r"[-_]\w", question[match.end() :]):
            continue
        before = _words(question[: match.start()])
        after = " " + _words(question[match.end() :])
        name = _BOUNDARY.split(before)[-1].strip()
        if re.match(r"\s+(?:named|called)\s+", after):
            explicit = re.search(
                r"\b" + match[0] + r"\s+(?:named|called)\s+([\w.-]+)", question, re.I
            )
            if explicit:
                targets.add(_words(explicit[1]))
                continue
        if re.search(r"\b(?:actual|ordinary|generic)$", name) and re.match(
            r"\s+(?:records|data|workloads|resources|instances)\b", after
        ):
            continue
        if match[0].casefold() == "example" and re.fullmatch(
            r"(?:\d+|one|two|three|four|five|six|seven|eight|nine|ten|several|some|many|any|these|those)",
            name,
        ):
            continue
        if re.search(r"\b(?:managed|controlled|backed|driven|based)$", name) and re.match(
            r"\s+(?:replicas?|instances?|processes?|workers?|resources?)\b", after
        ):
            continue
        if not name:
            named = re.match(r"\s+(?:named|called)\s+([\w-]+)", after)
            name = named[1] if named else ""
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
    comparing = re.search(r"\b(?:compare|contrast|distinguish|differ|versus|difference)\b", query)
    if comparing:
        mentioned = {t for t in targets if f" {t} " in f" {_words(claim)} "}
        if not mentioned and not operations:
            # Bind a claim about the other side of a comparison to its own source.
            facets = requirements(question)
            target_terms = set().union(*(terms(target) for target in targets))
            citation_terms: dict[str, set[str]] = {}
            for locator, quote in citations:
                citation_terms.setdefault(locator, set()).update(terms(quote))
            for facet in facets:
                if any(f" {t} " in f" {_words(facet)} " for t in targets):
                    continue
                focus = terms(facet) - set().union(*(terms(f) for f in facets if f != facet))
                if not candidate and (target_terms - terms(facet)) & terms(claim):
                    continue
                if (
                    len(focus) >= 2
                    and citations
                    and all(
                        len(focus & words & (focus if candidate else terms(claim))) >= 2
                        for words in citation_terms.values()
                    )
                ):
                    return None if candidate else assertion_rejection(claim, citations)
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
            # A compound example name may qualify a filename with a technology.
            # Require an explicit scope quote from the same cited file and section.
            if (
                not operations
                and re.search(r"\b" + re.escape(target) + r" (?:example|tutorial)\b", query)
                and any(
                    other.rsplit(" | position ", 1)[0] == locator.rsplit(" | position ", 1)[0]
                    and example_scope_quote(target, other, quote)
                    for other, quote in citations
                )
            ):
                names.add(" ".join(target.split()[1:]))
            for label, alias in re.findall(
                r"\b([\w-]+)(?:\s+(?:service|application|project))?\s*[\(,]\s*(?:also (?:known|called)(?: as)?|aka)\s+([\w-]+)",
                locator + " " + excerpt,
                re.I,
            ):
                pair = {_words(label), _words(alias)}
                if target in pair:
                    names.update(pair)
            in_locator = any(f" {name} " in f" {_words(locator)} " for name in names)
            # Shell statements in a quoted manifest scalar belong to that
            # entity. A semicolon inside the scalar does not start a new scope.
            boundaries = [
                m.span()
                for m in re.finditer(
                    r'"(?:\\.|[^"\\\n])*"|`[^`\n]*`|(?P<boundary>(?<=[.!?])\s+|\n+|;\s+|\b(?:whereas|but)\b)',
                    excerpt,
                    re.I,
                )
                if m.lastgroup == "boundary"
            ]
            lines = [
                s
                for start, end in zip(
                    [0, *(b for _, b in boundaries)],
                    [*(a for a, _ in boundaries), len(excerpt)],
                    strict=True,
                )
                if (s := excerpt[start:end])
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


def _cross_interface_operation(question: str, claim: str, citations: list[tuple[str, str]]) -> bool:
    """A procedure shown for a CLI or SDK cannot establish a direct API operation."""
    api = r"\b(?:REST(?:ful)?|HTTP|web)\s+API\b"
    alternative = r"\b(?:SDKs?|CLI|command[- ]line (?:interface|tool))\b"
    if not (re.search(r"\bhow\b", question, re.I) and re.search(api, question, re.I)):
        return False
    if not re.search(api, claim, re.I):
        return False
    for operation in (
        r"creat(?:e[ds]?|ing|ion)",
        r"delet(?:e[ds]?|ing|ion)",
        r"updat(?:e[ds]?|ing)",
    ):
        verb = rf"\b{operation}\b"
        operation_claim = re.search(verb, claim, re.I)
        if not operation_claim or not re.search(verb, question, re.I):
            continue
        if re.search(
            r"\b(?:cannot|unable|undocumented|does not|not documented|insufficient)\b[^;.!?]{0,75}$",
            claim[: operation_claim.start()],
            re.I,
        ) or re.match(
            r"\s+(?:(?:procedure|steps?|instructions?|request|operation)\s+)?"
            r"(?:is|are)\s+(?:undocumented|unsupported|not (?:documented|described|shown))\b",
            claim[operation_claim.end() :],
            re.I,
        ):
            continue
        other_interface = False
        for locator, quote in citations:
            for sentence in re.split(r"(?<=[.!?;])\s+|\n+|\b(?:whereas|but)\b", quote, flags=re.I):
                if not re.search(verb, sentence, re.I):
                    continue
                if re.search(r"\b(?:not|cannot|never|unsupported)\b", sentence, re.I):
                    continue
                if re.search(api, sentence, re.I) and (
                    not re.search(alternative, sentence, re.I)
                    or re.search(
                        rf"(?:{alternative}\s+(?:and|or)\s+(?:the\s+)?{api}|"
                        rf"{api}\s+(?:and|or)\s+(?:the\s+)?{alternative})",
                        sentence,
                        re.I,
                    )
                ):
                    return False
                if re.search(alternative, sentence, re.I):
                    other_interface = True
                elif re.search(api, locator, re.I) or re.search(
                    r"\b(?:GET|POST|PUT|PATCH|DELETE)\s+/", sentence
                ):
                    return False
        if other_interface:
            return True
    return False


def assertion_rejection(claim: str, citations: list[tuple[str, str]]) -> str | None:
    clauses = re.split(
        r";\s+|\s+(?:whereas|while|and also)\s+|\s*\(\s*(?:e\.g\.,?|for example,?)\s+|(?<=[.!?])\s+(?=[A-Z])|\s+and\s+(?=(?:the\s+)?[\w-]+\s+(?:is|are|records?|requires?|retains?|returns?|tracks?|limits?|controls?)\b)",
        claim,
    )
    if len(clauses) < 2:
        # A short standalone assertion needs supporting evidence too. Check
        # against the cited text, never the user's question or the source title.
        cited = " ".join(quote for _, quote in citations)
        words = terms(claim)
        if words and not words.intersection(terms(cited)):
            return technical_rejection(claim, cited) or "no_claim_evidence_overlap"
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
        r"\b(?:exclusive (?:access|ownership)|mutual exclusion|"
        r"(?:prevents?|stops?|blocks?) (?:any )?other \w+ from "
        r"(?:taking|acquiring|claiming|processing|consuming)|"
        r"(?:no other \w+ (?:can|may)|other \w+ (?:cannot|can't)) "
        r"(?:take|acquire|claim|process|consume))\b",
        r"\b(?:no other \w+ will|other \w+ (?:will not|won't)) (?:see|receive)\b",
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


def command_markup(text: str) -> str:
    """Give recognized CLI lines in Markdown fences the same checks as inline commands."""

    def replace_block(match: re.Match[str]) -> str:
        lines = match[1].strip().splitlines()
        marked = []
        for line in lines:
            command = line.strip().removeprefix("$ ").strip()
            if re.match(r"^(?:kubectl|helm|databricks|git|docker)\s+", command):
                marked.append(f"`{command}`")
            else:
                marked.append(line)
        return "\n".join(marked)

    return re.sub(
        r"```(?:bash|sh|shell|console|powershell)?[ \t]*\r?\n?([^`]*?)```",
        replace_block,
        text,
        flags=re.I,
    )


def normalized(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).replace("\u2011", "-").replace("\u2010", "-")
    return " ".join(text.split())


def supported_command(
    question: str, claim: str, citations: list[tuple[str, str]]
) -> tuple[str, int] | None:
    """Keep documented commands from the same citation when an output assertion fails."""
    if not re.search(
        r"\b(?:how|command|check|view|inspect|retrieve|monitor|list|show)\b", question, re.I
    ):
        return None
    supported: dict[int, list[str]] = {}
    for command in dict.fromkeys(_COMMAND.findall(command_markup(claim))):
        if not re.fullmatch(
            r"(?:kubectl|helm|git|docker|databricks) (?:[\w-]+ )?(?:get|logs|describe|inspect|show|list|status) [\w./ =<>:-]+"
            r"|kubectl wait [\w./ =:-]+",
            command,
        ) or re.search(r"\b(?:secret|secrets|credentials?|tokens?|passwords?)\b", command, re.I):
            continue
        fact = f"The documented example uses `{command}`."
        for index, (locator, quote) in enumerate(citations):
            if re.search(r"\b(?:avoid|never|do not|must not|deprecated)\b", quote, re.I):
                continue
            if (
                technical_rejection(fact, quote) is None
                and grounding_rejection(question, fact, [(locator, quote)]) is None
            ):
                supported.setdefault(index, []).append(fact)
    if not supported:
        return None
    # Keep citations local. A step from a different example cannot complete
    # this procedure. Preserve draft order within the chosen citation.
    index = max(supported, key=lambda i: len(supported[i]))
    facts: list[str] = []
    for fact in supported[index]:
        if len(" ".join([*facts, fact])) <= 1200:
            facts.append(fact)
    return (" ".join(facts), index) if facts else None


def cited_method_call(claim: str, citations: list[tuple[str, str]]) -> tuple[str, int] | None:
    """Extract a literal call for subsequent validation against the requested example."""
    for call in re.findall(r"`([A-Za-z_]\w*(?:\.\w+)+\([\w ,=.\-]*\))`", claim):
        if re.search(r"password|secret|credential|token|private_key", call, re.I):
            continue
        fact = f"The example contains the call `{call}`."
        for index, (_, quote) in enumerate(citations):
            if not re.search(r"(?<![\w.])" + re.escape(call), quote) or re.search(
                r"\b(?:never|avoid|deprecated|do not|must not)\b", quote, re.I
            ):
                continue
            if technical_rejection(fact, quote) is None:
                return fact, index
    return None


def technical_rejection(claim: str, quotes: str) -> str | None:
    claim, quotes = normalized(command_markup(claim)), normalized(quotes)
    # An excerpt can explicitly state a documentation limitation. Failing to
    # retrieve a passage cannot establish a categorical statement about a manual.
    for clause in re.split(r"(?<=[.!?;])\s+", claim):
        if (
            re.search(
                r"\b(?:documentation|documents?|guide|manual|source)\s+(?:does not|do not|doesn't|don't|never)\s+"
                r"(?:document|mention|describe|cover|list|explain|specify|provide|include|show)\b"
                r"|\b(?:is|are) not documented (?:in|by)\b",
                clause,
                re.I,
            )
            and clause.casefold().strip(" .;") not in quotes.casefold()
        ):
            return "unverified_document_absence"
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
    plain = re.sub(r"`[^`]*`", " ", claim)
    for match in re.finditer(
        r"(?:^|\b(?:run|execute|use)\s+)(?P<command>(?:kubectl|databricks|helm|docker|git)\s+"
        r"[a-z][\w-]*\b[^,;!?`]*?)(?=\.(?:\s|$)|[,;!?`]|$)"
        r"|(?P<wait>\bkubectl\s+wait\b[^,;!?`]*?)(?=\.(?:\s|$)|[,;!?`]|$)",
        plain,
        re.I,
    ):
        invocation = match["command"] or match["wait"]
        if not re.search(r"""['"\\]""", invocation):
            invocation = invocation.partition(" (")[0]
        if re.match(r"\S+\s+(?:to|for|with|is|can)\b", invocation, re.I):
            continue
        commands.append(
            re.split(r"\s+(?:to|until|then|which|where|whereas|and|or)\b", invocation, maxsplit=1)[
                0
            ].strip()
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
    units = {"$": "dollar", "€": "euro", "£": "pound"}
    text = re.sub(
        r"([$€£])\s*(\d+(?:\.\d+)?)",
        lambda m: format(Decimal(m[2]).normalize(), "f") + units[m[1]],
        text,
    )
    text = re.sub(
        r"\b(\d+(?:\.\d+)?)\s+(dollars?|euros?|pounds?|USD|EUR|GBP)\b",
        lambda m: format(Decimal(m[1]).normalize(), "f") + m[2].lower().removesuffix("s"),
        text,
        flags=re.I,
    )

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
