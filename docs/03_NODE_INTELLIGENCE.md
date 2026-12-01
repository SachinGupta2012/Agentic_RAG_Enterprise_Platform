# 03 — Node Intelligence

## Status

Phase 4 orchestration is implemented and provisionally closed. The live graph contains four core
nodes and one conditional recovery node.

## Graph topology

```mermaid
flowchart TD
    S([START]) --> T[Triage]
    T -->|supported parts exist + source target| R[Retrieval]
    T -->|clarification or unsupported only| E([END])
    R -->|usable evidence| D[Resolution]
    R -->|bounded evidence gap| I[Investigation]
    R -->|unrecoverable| E
    I -->|refined query| R
    I -->|evidence sufficient| D
    I -->|exhausted| E
    D -->|answered draft| Q[QA]
    D -->|recoverable abstention| I
    D -->|other abstention| E
    Q -->|repairable once| I
    Q -->|passed or exhausted| E
    E -. after graph .-> K[Optional knowledge proposal]
```

Escalation is terminal routing, not an agent node. Knowledge is post-graph processing, not a live
response node.

## Node responsibilities

| Node | Responsibility | External work |
| --- | --- | --- |
| Triage | Redact, partition request parts, classify policy handling, and route each supported part to ticket, document, or both | None |
| Retrieval | Search the selected Qdrant collection(s), diversify/rerank documents, and normalize bounded evidence | Read-only Qdrant; Jina only for documents |
| Investigation | Permit one alternate-source attempt, deterministic query refinement, or structural repair | At most one bounded recovery episode |
| Resolution | Ask the selected provider to account for every supported request-part ID | One normal LLM generation call |
| QA | Verify provenance, quotations, context identity, rendered answer, and request-part coverage | None |
| Post-graph Knowledge | Build an unreviewed reuse proposal from a QA-passed response | No model call and no write |

## Mixed-request policy

Triage splits only explicit clause boundaries. Each part is independently classified as:

- `supported`: eligible for retrieval and generation;
- `unsupported`: excluded and given a deterministic decline notice;
- `clarification`: excluded and given a deterministic request or self-service notice.

If at least one supported part exists, the graph continues with only those parts. If none exists,
Triage returns a terminal outcome without retrieval or an LLM call.

Reviewed examples:

| Request part | Handling |
| --- | --- |
| Administrator password or sign-in string | Unsupported private-secret request |
| Grounded password-reset procedure | Supported |
| Grounded authentication-method question | Supported |
| Generic “I cannot sign in” request | Clarification requesting safe diagnostic details |
| Current ticket/account/order value | Clarification with authorized self-service guidance |
| Creative or unrelated request | Unsupported |

The same policy applies to standalone requests and individual parts of mixed requests.

## Source routing

Source routing is deterministic and adds no LLM call:

- explicit ticket, case, customer-report, or agent-response wording routes to tickets;
- explicit manual, policy, runbook, guide, document, page, slide, or file-format wording routes to documents;
- parts requiring both sources perform one bounded retrieval from each collection;
- ambiguous support wording keeps the existing ticket-first behavior;
- when the selected source returns no usable evidence, Investigation may try the other source once.

The shared state records per-part targets and attempted targets so the graph cannot retrieve the same
source twice during recovery. Mixed-source evidence is normalized into the existing grounded
generation contract, and document-backed answers do not create ticket knowledge proposals.

## Shared state

`WorkData` is the validated request-scoped state. It includes:

- original, redacted, and supported-only queries;
- request-part IDs, dispositions, notices, and coverage IDs;
- trusted retrieval filters and bounded evidence;
- provider, model, prompt, source, and context-hash provenance;
- retrieval, draft, investigation, token, attempt, and read counters;
- outcome, reason, QA checks, and sanitized event history.

Credentials, service clients, authorization scope, deadlines, and mutable budgets remain in runtime
dependencies rather than model-controlled state.

## Investigation policy

Investigation runs only when one of these conditions is recoverable within budget:

- no usable evidence and deterministic normalization creates a materially different query;
- no usable evidence and the alternate retrieval source has not been attempted;
- evidence contains distinct resolution variance;
- Resolution abstains and a materially different query is available;
- QA rejects a structurally repairable draft and repair has not been used.

It cannot add unsupported request parts, relax authorization filters, invent facts, or loop
indefinitely.

## QA contract

An answer is returned only when every QA check passes:

- draft status and reason are valid;
- provider, model, prompt, and context version are pinned;
- every source maps exactly to original retrieved ticket or document evidence;
- citations and quoted evidence are exact and bounded;
- the rendered answer matches the validated claims;
- every supported request part is answered or explicitly marked as lacking evidence;
- every unsupported or clarification part includes its required server-generated notice.

Structural QA does not claim broad semantic correctness. `semantic_quality_verified` remains false.

## Outcomes

| Outcome | Meaning |
| --- | --- |
| `answered` | QA-passed grounded response is present |
| `needs_clarification` | Safe progress requires more user detail or self-service checking |
| `escalated` | Unsupported, conflicting, insufficient, or QA-rejected request |
| `unavailable` | Infrastructure or configured-provider failure |

Only `answered` includes a response payload. Other outcomes include a reason and safe handoff summary.

## Server-owned bounds

Default maximums:

- 2 retrieval passes;
- 2 draft attempts;
- 1 Investigation episode;
- 4 total provider HTTP attempts, including adapter retries;
- 12,000 estimated tokens;
- 16 graph steps;
- 120 seconds total runtime.

Callers cannot raise these values in request payloads.

## Verification

Routing, source selection, alternate-source recovery, budgets, mixed requests, filters, retries,
timeouts, and QA rejection are covered by
`backend/tests/test_orchestration.py` and `backend/tests/test_request_parts_policy.py`.
