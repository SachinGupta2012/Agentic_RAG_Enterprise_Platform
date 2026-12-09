# Grounding and completeness follow-up

## What changed

| Failure mode | Change | Where to look |
| --- | --- | --- |
| A command, value or policy is copied from another example | Check the named subject, applicable operation and technical details against the claim's own citations. Reject instructions from a different service. | `generation/grounding.py`, `generation/service.py`, `documents/answering.py` |
| An invalid claim suppresses a valid sibling | Keep independently verified claims, disclose missing coverage and show partial status in chat. An invalid response envelope or unknown request-part owner still fails validation. | `generation/service.py`, `agents/graph.py`, `frontend/src/Chat.tsx` |
| A compound question loses a facet | Preserve comparison operands during decomposition. Within the existing budget, give distinct request parts an early evidence slot when a matching candidate exists. Request separate grounded claims for procedural steps. | `agents/request_parts.py`, `agents/source_router.py`, `agents/graph.py` |
| A private signing key is treated as a support topic | Apply the credential policy before retrieval. A mixed request can still receive an answer to its supported part. | `agents/request_parts.py`, `documents/answering.py`, `generation/service.py` |
| Durable progress takes multiple database round trips | Pipeline the transaction-local timeouts and conditional event append. Each event still commits before delivery. | `services/conversations.py` |
| A repair starts despite insufficient local quota | Check the previous prompt reservation and remaining attempt and token limits before Investigation. Record skipped repairs and release unused reservations when a run is denied before HTTP. | `agents/graph.py`, `core/io_budget.py`, `providers/chat.py` |

Backend module paths in this table are relative to `backend/app/`.

## Locating an incomplete answer

The local comparison runner accepts `--coverage-probes` with reviewed evidence and answer phrases
and an optional expected request part. Its output tracks the recognized part, candidate text,
delivered evidence, generated claim and verified claim. Start with the first missing stage.
A missing candidate points to retrieval or routing. A candidate omitted from delivery points to
ranking, truncation or context packing. Delivered evidence missing from the draft points to
generation. A draft claim missing from the answer points to validation. A skipped repair is
recorded separately. Phrase matching can miss a valid paraphrase. Inspect the cited text before
assigning a semantic verdict.

## Checks and measurements

- With a synthetic Juniper deployment guide, live Groq returned a cited deployment command in
  one HTTP attempt. The same graph declined deployment instructions for an undocumented Aurora
  service and refused a private signing key. Each refusal used zero model calls.
- Eight paired Neon measurements per implementation used alternating order. Mean time for one
  durable progress write fell from 1.382 s to 1.024 s (26%). Median fell from 1.203 s to 0.959 s.
  All 16 events were committed and replayable. This experiment measures a single write, excluding
  generation, retrieval and browser delivery. The live commit, replay and cancellation test passed.
- The offline backend gate passed 373 tests. Twelve integration cases were deselected. The two
  preprocessing suites that exercise evaluation parquet files were excluded. Ruff, mypy, four
  frontend unit tests, the Vite build and five Playwright tests passed.

## Acceptance boundary

These checks confirm the reported failure mechanisms on controlled inputs. Scope checks use
explicit names and source metadata. Aliases, implicit relationships, conflicting procedures and
fluent paraphrases still require review. A model can omit a facet without producing a rejected claim.
Local quota admission cannot predict an upstream limit or a concurrent reservation.

This follow-up did not read evaluation data, contact Qdrant or remeasure the 30-question cohort.
Corpus-level completeness, actual token savings, mean and P95 chat latency and the four known
limitations (Q038, Q045, Q048 and Q052) remain open for acceptance.
