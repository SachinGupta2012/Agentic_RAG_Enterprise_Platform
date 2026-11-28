# 07 — FlashRank Reranking

## Status

**Not implemented.** The current retrieval path uses Qdrant dense, sparse, or reciprocal-rank-fused
hybrid results directly.

## Why this document exists

Reranking is a plausible future optimization, but adding it before measuring the existing hybrid
baseline would increase latency, dependencies, memory use, and operational complexity without proven
benefit. This document defines the decision boundary so developers do not assume FlashRank already
participates in retrieval.

## Current retrieval flow

```text
query
  -> dense and/or sparse Qdrant search
  -> reciprocal-rank fusion for hybrid mode
  -> top-k bounded hits
  -> payload fetch
  -> generation context
```

There is no cross-encoder stage between Qdrant and generation.

## Proposed future flow

```text
query
  -> retrieve a bounded candidate set
  -> FlashRank reranker
  -> select final top-k
  -> payload fetch or bounded context
```

The exact placement depends on whether the reranker needs full payload text. Fetching full payloads
for every candidate may cost more than the ranking improvement justifies.

## Preconditions for implementation

Do not implement reranking until all of these are available:

1. a frozen retrieval benchmark with independently reviewed relevance labels;
2. baseline dense, sparse, and hybrid accuracy and latency;
3. a representative candidate-depth experiment;
4. an explicit maximum latency and memory budget;
5. evidence that reranking improves a declared metric beyond observed variance;
6. a license, model-size, and deployment review for the selected FlashRank model.

## Required experiment

Compare at minimum:

| Variant | Candidate depth | Final depth |
| --- | ---: | ---: |
| Hybrid baseline | 10 | 10 |
| Hybrid + reranker | 20 | 10 |
| Hybrid + reranker | 50 | 10 |

Measure:

- nDCG@5;
- Precision@5;
- pooled Recall@10;
- P50 and P95 end-to-end retrieval latency;
- memory usage and model initialization time;
- context quality for the generation layer.

Use the same query set and frozen qrels for every variant. Do not judge only the documents returned
by the new reranker.

## Integration requirements

If approved, implementation must:

- be behind a server-controlled feature flag;
- cap candidate count and text length;
- preserve original Qdrant rank, score, and ticket provenance;
- never receive the evaluation split as a corpus;
- fail closed or fall back to the unchanged ranked list according to a documented policy;
- avoid downloading a model during an API request;
- include unit, latency, and equivalence tests;
- record reranker name/version in evaluation reports and response provenance.

## Rejection criteria

Do not ship FlashRank if it:

- does not produce a meaningful frozen-benchmark improvement;
- materially worsens P95 latency or memory use beyond the declared budget;
- requires sending ticket text to a new external service;
- weakens tenant filters, provenance, or deterministic failure behavior;
- introduces model downloads or unbounded candidate processing at request time.

## Current decision

Continue using the measured Qdrant hybrid baseline. Revisit reranking only after authoritative
retrieval labels and production latency targets exist.
