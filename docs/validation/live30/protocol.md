# Controlled live-chat comparison

The baseline contains the 30 numbered submissions and the user's provisional judgments.
The cancelled duplicate is excluded. Historical snapshots contain the stored public
result and graph events for only these runs. Raw candidates, rejected drafts and
the delivered input text were not stored in the historical workflow table.

Each candidate run uses the ordinary persistence and SSE endpoints, one new turn per
query, conversation context off, default retrieval parameters, Groq only, serial
admission and a free-tier pacing interval. Client timing starts immediately before
submission. Run IDs and actual terminal outcomes are retained. Never count a missing
run, quota failure, or structural QA pass as a semantic success. Report streaming HTTP
timing separately from browser paint. Do not pool the four historical regression
controls or four new controls into the primary denominator.

Score a response correct only when all material parts match the reviewed expected
coverage, each material claim is supported by its cited excerpts, and requested
procedures or comparisons are complete. For known negatives, a correctly scoped
evidence limitation counts as correct. A service failure never counts as abstention.
For case 25 a bare fallback is partial under the original manual judgment.
Use the supplied per-question judgments and corrections as the fixed rubric.
All post-run assessments remain provisional until human confirmation.
Report P95 with its percentile convention, averages across all terminal submissions,
reserved tokens separately from reported tokens, and the number of usage reports.
The six-case heading diagnostic is a retrieval proxy, not a passage-relevance judgment.
