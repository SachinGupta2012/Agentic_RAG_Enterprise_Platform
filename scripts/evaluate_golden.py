"""Read-only, collection-isolated golden retrieval diagnostics. Never pass labels to search."""

import argparse
import asyncio
import hashlib
import json
import math
import sys
import time
from collections import Counter, defaultdict
from contextlib import ExitStack
from pathlib import Path
from zipfile import ZipFile

from qdrant_client import models

from app.core.config import get_settings
from app.documents.dependencies import get_document_store
from app.retrieval.dependencies import get_ticket_store
from app.retrieval.pii import redact_pii


async def live_chat(args):
    from compare_live_chat import run as stream_cases

    with ZipFile(args.archive) as archive:
        cases = []
        for kind in ("documents", "tickets"):
            questions = rows(archive, f"questions_only/{kind}/{args.split}.jsonl")
            if args.per_source is not None:
                questions.sort(key=lambda q: hashlib.sha256(q["question_id"].encode()).digest())
                questions = questions[: args.per_source]
            cases.extend(
                {"id": q["question_id"], "group": kind, "query": q["question"]} for q in questions
            )
    # Interleave source types so a provider or database outage does not affect
    # only a single corpus. No reference answer or source hint enters the API.
    cases.sort(key=lambda case: hashlib.sha256(case["id"].encode()).digest())
    await stream_cases(args.output, 0, supplied_cases=cases, resume_supplied=args.resume)


async def pipeline(args):
    """Measure evidence through the first generation boundary or earlier terminal state."""
    from unittest.mock import patch

    from app.agents import graph as graph_module
    from app.agents.config import get_orchestration_settings
    from app.agents.graph import Orchestrator
    from app.agents.state import OrchestrationRequest
    from app.documents.dependencies import get_document_retriever
    from app.generation import service as generation_module
    from app.generation.config import get_generation_settings
    from app.generation.coverage import CoverageProbe, coverage_probes, observe_coverage
    from app.generation.service import ResponseService, review_chunk_ids
    from app.providers.chat import ProviderError

    class StopAtPrompt:
        reached = False
        selected: list[str]

        def complete(self, system, user):
            self.reached = True
            mapping = review_chunk_ids.get() or {}
            self.selected = [
                mapping.get(s["ticket_id"], s["ticket_id"]) for s in json.loads(user)["sources"]
            ]
            raise ProviderError("Diagnostic stop after prompt assembly")

    graph = Orchestrator(get_orchestration_settings())
    recorder = StopAtPrompt()
    service = ResponseService(get_generation_settings(), {"groq": recorder})

    def observe_sources(stage, sources):
        for s in sources:
            source = (
                s.customer_query.partition(" | ")[0]
                if s.ticket_id.startswith("DOC:")
                else s.ticket_id
            )
            observe_coverage(stage, s.resolution, source)

    pack = generation_module.bound_sources

    def retrieval_pack(sources, max_chars):
        bounded = pack(sources, max_chars)
        observe_sources("retrieval_packed", bounded)
        return bounded

    def prompt_pack(sources, max_chars):
        observe_sources("scope_admitted", sources)
        bounded = pack(sources, max_chars)
        observe_sources("prompt_bounded", bounded)
        return bounded

    with ExitStack() as stack:
        # Observe both packers in this diagnostic process, using their real results.
        stack.enter_context(patch.object(graph_module, "bound_sources", retrieval_pack))
        stack.enter_context(patch.object(generation_module, "bound_sources", prompt_pack))
        archive = stack.enter_context(ZipFile(args.archive))
        stream = stack.enter_context(args.output.open("x", encoding="utf8"))
        selected = set(getattr(args, "case_id", None) or ())
        found = set()
        for kind in ("documents", "tickets"):
            prefix = f"development_validation/{kind}/{args.split}"
            cases = [
                c
                for c in rows(archive, prefix + ".jsonl")
                if not selected or c["question_id"] in selected
            ]
            if not cases:
                continue
            required = {key for c in cases for key in c["supporting_evidence_ids"]}
            evidence = {
                e["evidence_id"]: e
                for e in rows(archive, prefix + "_evidence.jsonl")
                if e["evidence_id"] in required
            }
            for i, case in enumerate(cases):
                found.add(case["question_id"])
                tracked = {
                    key: CoverageProbe(
                        evidence[key]["quote"], "", source=evidence[key]["source_id"]
                    )
                    for key in case["supporting_evidence_ids"]
                }
                token = coverage_probes.set(tuple(tracked.values()))
                chunk_token = review_chunk_ids.set({})
                recorder.reached = False
                recorder.selected = []
                try:
                    result, _ = await graph.run(
                        OrchestrationRequest(query=case["question"]),
                        get_ticket_store(),
                        service,
                        document_retriever=get_document_retriever(),
                    )
                finally:
                    coverage_probes.reset(token)
                    review_chunk_ids.reset(chunk_token)
                stream.write(
                    json.dumps(
                        {
                            "id": case["question_id"],
                            "kind": kind,
                            "reason": "prompt_captured" if recorder.reached else result.reason,
                            "selected_chunk_ids": recorder.selected,
                            "read_operations": result.counters.get("read_operations"),
                            "evidence": {key: sorted(p.stages) for key, p in tracked.items()},
                        }
                    )
                    + "\n"
                )
                stream.flush()
                if i % 25 == 0:
                    print(
                        kind,
                        i + 1,
                        "prompt_captured" if recorder.reached else result.reason,
                        flush=True,
                    )
        if selected - found:
            raise ValueError(f"Unknown case IDs in the requested split: {sorted(selected - found)}")


def rows(archive, name):
    with archive.open(name) as stream:
        return [json.loads(line) for line in stream if line.strip()]


def rejected_claims(attempt):
    """Resolve rejected claim references against the exact prompt for local review."""
    try:
        claims = json.loads(attempt.get("draft", ""))["claims"]
    except (ValueError, KeyError, TypeError):
        return []
    by_id = {s["source_id"]: s for s in attempt["context"]["sources"]}
    rejected = []
    for index, reason in attempt.get("rejected_claims", []):
        if index >= len(claims):
            continue
        claim = claims[index]
        quotes = []
        for ref in claim.get("evidence", []):
            source = by_id.get(ref.get("source_id"), {})
            passages = {p["passage_id"]: p["text"] for p in source.get("passages", [])}
            quote = ref.get("quote") or passages.get(ref.get("passage_id"))
            text = source.get("resolution") or " ".join(passages.values())
            quotes.append({"quote": quote, "verbatim": bool(quote and quote in text)})
        rejected.append({"claim": claim.get("text"), "reason": reason, "evidence": quotes})
    return rejected


def review(args):
    """Print a bounded worksheet for semantic review after predictions are frozen."""
    with ZipFile(args.archive) as archive:
        gold = {
            r["question_id"]: r
            for kind in ("documents", "tickets")
            for r in rows(archive, f"development_validation/{kind}/{args.split}.jsonl")
        }
    with args.output.open(encoding="utf8") as stream:
        from itertools import islice

        for line in islice(stream, args.start, args.start + args.count):
            run = json.loads(line)
            case = gold[run["id"]]
            result = run["result"]
            answer = result.get("response") or {}
            cites = answer.get("sources", [])
            print(
                json.dumps(
                    {
                        "id": run["id"],
                        "question": case["question"],
                        "expected": case["reference_answer"],
                        "required_claims": [
                            c["claim"] for c in case["required_claims"] if c["required"]
                        ],
                        "required_steps": case.get("required_steps", []),
                        "expected_outcome": case["expected_outcome"],
                        "known_sources": case["source_ids"],
                        "answer": answer.get("answer") or result.get("handoff_summary"),
                        "citations": [
                            [c.get("source", c["source_record_id"]), c["quote"]] for c in cites
                        ],
                        "claim_citations": [
                            [c["text"], [[e["source_id"], e["quote"]] for e in c["evidence"]]]
                            for c in answer.get("claims", [])
                        ],
                        "reason": result.get("reason"),
                        "rejected": [c for a in run["attempts"] for c in rejected_claims(a)],
                        "whole_draft_rejections": [
                            a["rejection"] for a in run["attempts"] if a.get("rejection")
                        ],
                    }
                )
            )


def requests(query, k, documents):
    settings = get_settings()
    text = redact_pii(query)[0]
    searches = [
        {"query": models.Document(text=text, model=model), "using": vector}
        for model, vector in (
            (settings.qdrant_dense_model, settings.qdrant_dense_vector),
            (settings.qdrant_sparse_model, settings.qdrant_sparse_vector),
        )
    ]
    fields = ["source", "text"] if documents else ["agent_response", "customer_query", "subject"]
    individual = [
        models.QueryRequest(**search, limit=k, with_payload=fields) for search in searches
    ]
    hybrid = models.QueryRequest(
        prefetch=[
            models.Prefetch(**search, limit=max(k, settings.retrieval_prefetch_limit))
            for search in searches
        ],
        query=models.RrfQuery(rrf=models.Rrf(k=settings.retrieval_rrf_k)),
        limit=k,
        with_payload=fields,
    )
    return [*individual, hybrid]


def measure(points, sources, evidence, documents):
    ids, found = [], set()
    for point in points:
        payload = point.payload or {}
        source = payload.get("source") if documents else str(point.id)
        ids.append(source)
        for item in evidence:
            if item["source_id"] != source:
                continue
            text = payload.get(
                "text" if documents else item.get("source_field", "agent_response"), ""
            )
            if " ".join(item["quote"].split()).casefold() in " ".join(text.split()).casefold():
                found.add(item["evidence_id"])
    ranks = [i for i, item in enumerate(ids, 1) if item in sources]
    return {
        "recall": len(set(ids) & sources) / len(sources) if sources else None,
        "rr": 1 / ranks[0] if ranks else (0 if sources else None),
        "matched_evidence": sorted(found),
    }


def run(args):
    if args.k < 1 or args.batch < 1:
        raise ValueError("K and batch size must be positive")
    fingerprint = hashlib.sha256(args.archive.read_bytes()).hexdigest()
    done = set()
    if args.output.exists():
        for line in args.output.read_text(encoding="utf8").splitlines():
            saved = json.loads(line)
            if (saved["archive"], saved["split"], saved["k"]) != (fingerprint, args.split, args.k):
                raise ValueError("Existing output uses different inputs")
            done.add(saved["id"])
    with ZipFile(args.archive) as archive, args.output.open("a", encoding="utf8") as stream:
        for kind in ("documents", "tickets"):
            docs = kind == "documents"
            store = get_document_store() if docs else get_ticket_store()
            prefix = f"development_validation/{kind}/{args.split}"
            cases = rows(archive, prefix + ".jsonl")
            passages = {e["evidence_id"]: e for e in rows(archive, prefix + "_evidence.jsonl")}
            known_sources = defaultdict(set)
            for judgment in rows(archive, prefix + "_known_positive_qrels.jsonl"):
                if judgment["relevance"] > 0:
                    known_sources[judgment["question_id"]].add(judgment["source_id"])
            cases = [r for r in cases if r["question_id"] not in done]
            for i in range(0, len(cases), args.batch):
                batch = cases[i : i + args.batch]
                queries = [q for case in batch for q in requests(case["question"], args.k, docs)]
                start = time.monotonic()
                predictions = store.client.query_batch_points(
                    store.collection_name, requests=queries
                )
                duration = round((time.monotonic() - start) * 1000)
                if len(predictions) != len(queries):
                    raise ValueError("Incomplete response batch")
                for j, case in enumerate(batch):
                    evidence = [passages[e] for e in case["supporting_evidence_ids"]]
                    sources = known_sources[case["question_id"]]
                    stages = {
                        mode: measure(p.points, sources, evidence, docs)
                        for mode, p in zip(
                            ("dense", "sparse", "hybrid"),
                            predictions[3 * j : 3 * j + 3],
                            strict=True,
                        )
                    }
                    stream.write(
                        json.dumps(
                            dict(
                                id=case["question_id"],
                                archive=fingerprint,
                                split=args.split,
                                k=args.k,
                                kind=kind,
                                batch_ms=duration,
                                positives=len(sources),
                                evidence=len(evidence),
                                **stages,
                            )
                        )
                        + "\n"
                    )
                stream.flush()
                if i // args.batch % 8 == 0:
                    print(f"{kind} {min(i + args.batch, len(cases))}/{len(cases)}", flush=True)


def summarize_pipeline(archive, results, split, kind):
    cases = {
        c["question_id"]: c for c in rows(archive, f"development_validation/{kind}/{split}.jsonl")
    }
    support = [
        (r, c)
        for r in results
        if r["kind"] == kind
        for c in cases[r["id"]]["required_claims"]
        if c["kind"] == "supported"
    ]
    if not support:
        return
    stages = ["fused", "mmr"] if kind == "documents" else []
    stages.extend(["candidate", "excerpt"])
    for optional in ("retrieval_packed", "scope_admitted", "prompt_bounded", "delivered_joined"):
        if any(optional in seen for r, _ in support for seen in r["evidence"].values()):
            stages.append(optional)
    stages.append("delivered")
    previous = None
    for stage in stages:
        pairs = {
            (r["id"], key)
            for r, claim in support
            for key in claim["evidence_ids"]
            if stage in r["evidence"].get(key, [])
        }
        groups = sum(
            bool(c["evidence_ids"]) and all((r["id"], key) in pairs for key in c["evidence_ids"])
            for r, c in support
        )
        print(
            kind,
            stage,
            "exact gold passages",
            len(pairs),
            "carried forward",
            f"{len(previous & pairs)}/{len(previous)}" if previous is not None else "n/a",
            "fully matched groups",
            f"{groups}/{len(support)}",
        )
        previous = pairs


def offline_claim_controls(args):
    """Score the production claim guards with reference evidence and an unrelated passage."""
    from app.generation.grounding import grounding_rejection, technical_rejection

    selected = set(args.case_id)
    found = set()
    results = []
    with ZipFile(args.archive) as archive:
        for kind in ("documents", "tickets"):
            prefix = f"development_validation/{kind}/development"
            cases = [c for c in rows(archive, prefix + ".jsonl") if c["question_id"] in selected]
            found.update(c["question_id"] for c in cases)
            needed = {e for c in cases for e in c["supporting_evidence_ids"]}
            evidence = {
                e["evidence_id"]: e
                for e in rows(archive, prefix + "_evidence.jsonl")
                if e["evidence_id"] in needed
            }
            for case in cases:
                for claim in case["required_claims"]:
                    if (
                        claim["kind"] != "supported"
                        or not claim["required"]
                        or not claim["evidence_ids"]
                    ):
                        continue
                    for label in ("supported", "unrelated"):
                        citations = [
                            (
                                evidence[i]["source_id"],
                                evidence[i]["quote"]
                                if label == "supported"
                                else "Blue envelopes are available from reception.",
                            )
                            for i in claim["evidence_ids"]
                        ]
                        reason = grounding_rejection(
                            case["question"], claim["claim"], citations
                        ) or technical_rejection(
                            claim["claim"], " ".join(quote for _, quote in citations)
                        )
                        results.append(
                            {
                                "id": case["question_id"],
                                "claim_id": claim["claim_id"],
                                "control": label,
                                "result": reason or "accepted",
                            }
                        )
    if selected != found:
        raise ValueError(f"Unknown development IDs: {sorted(selected - found)}")
    with args.output.open("x", encoding="utf8") as out:
        for row in results:
            out.write(json.dumps(row) + "\n")
    print("Claim controls", dict(Counter((r["control"], r["result"]) for r in results)))


def summarize_chat(path):
    """Summarize durable primary outcomes independently of semantic grading."""
    from summarize_live_chat import series

    records = [json.loads(line) for line in path.read_text(encoding="utf8").splitlines()]
    if len({r["id"] for r in records}) != len(records):
        raise ValueError("Duplicate primary submission in chat results")
    counts = [r["result"].get("counters", {}) for r in records]
    print(
        "primary submissions",
        len(records),
        "outcomes",
        dict(Counter(r["result"].get("outcome", r["status"]) for r in records)),
    )
    print("reasons", dict(Counter(r["result"].get("reason", r["status"]) for r in records)))
    print("investigated", sum(c.get("investigations", 0) > 0 for c in counts))
    print(
        "totals",
        {
            k: sum(c.get(k, 0) for c in counts)
            for k in (
                "retrievals",
                "llm_http_attempts",
                "usage_reports",
                "reported_tokens",
                "tokens_reserved",
            )
        },
    )
    print(
        "workflow_ms",
        series(
            [
                r["result"]["total_latency_ms"]
                for r in records
                if r["result"].get("total_latency_ms") is not None
            ]
        ),
    )
    for key in ("first_event_ms", "first_workflow_event_ms", "first_answer_ms", "delivery_ms"):
        print(key, series([r["timing"][key] for r in records if key in r["timing"]]))
    for name in ("persistence.begin", "persistence.progress", "persistence.finish"):
        elapsed = [[s["ms"] for s in r["spans_ms"] if s["name"] == name] for r in records]
        print(name, "summed_ms_per_run", series([sum(values) for values in elapsed if values]))


def coverage_extent(matches):
    if not matches:
        return "no positive groups"
    if all(matches):
        return "all"
    return "some" if any(matches) else "none"


def summarize_grades(args):
    """Aggregate explicit semantic reviews without treating a QA pass as a correct answer."""
    predictions = [json.loads(line) for line in args.output.read_text(encoding="utf8").splitlines()]
    grades = [json.loads(line) for line in args.grades.read_text(encoding="utf8").splitlines()]
    by_id = {r["id"]: r for r in grades}
    with ZipFile(args.archive) as archive:
        cases = {
            q["question_id"]: q
            for kind in ("documents", "tickets")
            for q in rows(archive, f"development_validation/{kind}/{args.split}.jsonl")
        }
        reference = {
            e["evidence_id"]: (e["source_id"], " ".join(e["quote"].casefold().split()))
            for kind in ("documents", "tickets")
            for e in rows(archive, f"development_validation/{kind}/{args.split}_evidence.jsonl")
        }
    ids = {r["id"] for r in predictions}
    if len(predictions) != len(ids) or len(by_id) != len(grades) or ids != by_id.keys():
        raise ValueError("Each saved primary request requires one matching review")
    if args.split == "validation" and ids != cases.keys():
        raise ValueError("Validation requires every question, including execution failures")
    verdicts = Counter()
    confusion = Counter()
    dispositions = defaultdict(Counter)
    actual_by_verdict = defaultdict(Counter)
    stage_rows = {}
    delivery_stage = "delivered_joined"
    evidence_by_verdict = defaultdict(Counter)
    if args.stage_results:
        stage_list = [
            json.loads(line) for line in args.stage_results.read_text(encoding="utf8").splitlines()
        ]
        stage_rows = {r["id"]: r["evidence"] for r in stage_list}
        if len(stage_list) != len(stage_rows) or not ids <= stage_rows.keys():
            raise ValueError("Each graded question needs a unique corresponding stage trace")
        if not any(
            delivery_stage in stages for row in stage_rows.values() for stages in row.values()
        ):
            delivery_stage = "delivered"
    for r in predictions:
        grade, case = by_id[r["id"]], cases[r["id"]]
        verdict = grade["verdict"]
        if grade["run"] != r["run"] or verdict not in {
            "strict",
            "partial",
            "incorrect",
            "incorrect_abstention",
            "execution_failure",
        }:
            raise ValueError(f"Invalid verdict or run for {r['id']}")
        verdicts[verdict] += 1
        dispositions[case["expected_outcome"]][verdict] += 1
        passages = defaultdict(list)
        for a in r["attempts"]:
            for source in a["context"]["sources"]:
                source_id = source["ticket_id"]
                if source_id.startswith("DOC:"):
                    source_id = source["customer_query"].partition(" | ")[0]
                body = source.get("resolution") or " ".join(
                    p["text"] for p in source.get("passages", [])
                )
                passages[source_id].append(" ".join(body.casefold().split()))
        required = [
            c["evidence_ids"]
            for c in case["required_claims"]
            if c["kind"] == "supported" and c["evidence_ids"]
        ]
        matched = [
            all(
                any(quote in body for body in passages[origin])
                for origin, quote in (reference[e] for e in group)
            )
            for group in required
        ]
        actual_by_verdict[verdict][coverage_extent(matched)] += 1
        if stage_rows:
            groups = [
                all(delivery_stage in stage_rows[r["id"]].get(e, []) for e in c["evidence_ids"])
                for c in case["required_claims"]
                if c["kind"] == "supported" and c["evidence_ids"]
            ]
            evidence_by_verdict[verdict][coverage_extent(groups)] += 1
        accepted = len((r["result"].get("response") or {}).get("claims", []))
        rejected = sum(len(a.get("rejected_claims", [])) for a in r["attempts"])
        for population, total in (("accepted", accepted), ("rejected", rejected)):
            values = grade[population]
            if len(values) != total or any(
                v not in {"supported", "unsupported", "uncertain"} for v in values
            ):
                raise ValueError(f"Each {population} claim needs a support judgment for {r['id']}")
            confusion.update((population, v) for v in values)
    print("strict", f"{verdicts['strict']}/{len(predictions)}", "all outcomes", dict(verdicts))
    print("by expected outcome", {k: dict(v) for k, v in dispositions.items()})
    print(
        "complete reference groups across actual captured attempts",
        {k: dict(v) for k, v in actual_by_verdict.items()},
    )
    if stage_rows:
        print(
            "complete reference groups in separate first-prompt trace at " + delivery_stage,
            {k: dict(v) for k, v in evidence_by_verdict.items()},
        )
    print("claim support audit", {"/".join(k): v for k, v in sorted(confusion.items())})
    for disposition, truth, label in (
        ("accepted", "unsupported", "false acceptance among judged unsupported claims"),
        ("rejected", "supported", "false rejection among judged supported claims"),
    ):
        denominator = sum(confusion[action, truth] for action in ("accepted", "rejected"))
        print(
            label, f"{confusion[disposition, truth]}/{denominator}" if denominator else "unmeasured"
        )


def summarize(path, archive_path, split, case_ids=()):
    results = [json.loads(line) for line in path.read_text(encoding="utf8").splitlines()]
    if case_ids:
        selected = set(case_ids)
        results = [r for r in results if r["id"] in selected]
        missing = selected - {r["id"] for r in results}
        if missing:
            raise ValueError(f"Saved trace has no results for {sorted(missing)}")
    with ZipFile(archive_path) as archive:
        for kind in ("documents", "tickets"):
            if results and "hybrid" not in results[0]:
                summarize_pipeline(archive, results, split, kind)
                continue
            eligible = {
                q["question_id"]
                for q in rows(archive, f"development_validation/{kind}/{split}.jsonl")
                if any(c["kind"] == "supported" for c in q["required_claims"])
            }
            positives = [r for r in results if r["id"] in eligible and r["positives"]]
            for mode in ("dense", "sparse", "hybrid"):
                values = [r[mode] for r in positives]
                if values:
                    print(
                        kind,
                        mode,
                        len(values),
                        json.dumps(
                            {
                                key: round(math.fsum(v[key] for v in values) / len(values), 4)
                                for key in ("recall", "rr")
                            }
                        ),
                        "verbatim evidence",
                        sum(len(v["matched_evidence"]) for v in values),
                        "/",
                        sum(r["evidence"] for r in positives),
                    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--split", choices=("development", "validation"), required=True)
    parser.add_argument("--k", type=int, default=5)
    parser.add_argument("--batch", type=int, default=3)
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--pipeline", action="store_true")
    parser.add_argument(
        "--claim-controls",
        action="store_true",
        help="Offline isolated claim guards on selected development references",
    )
    parser.add_argument(
        "--case-id",
        action="append",
        help="Select cases for saved retrieval summaries or live context-only runs",
    )
    parser.add_argument("--chat", action="store_true")
    parser.add_argument(
        "--resume", action="store_true", help="Continue a matching interrupted chat run"
    )
    parser.add_argument("--review", action="store_true")
    parser.add_argument("--grades", type=Path, help="Score run-linked semantic review JSONL")
    parser.add_argument(
        "--stage-results", type=Path, help="Join a matching stage trace to the completed grades"
    )
    parser.add_argument("--start", type=int, default=0)
    parser.add_argument("--count", type=int, default=3)
    parser.add_argument(
        "--per-source", type=int, help="Size of a fixed development chat sample per corpus"
    )
    args = parser.parse_args()
    if args.claim_controls:
        if (
            args.split != "development"
            or not args.case_id
            or any(
                (
                    args.live,
                    args.chat,
                    args.review,
                    args.grades,
                    args.pipeline,
                    args.resume,
                    args.stage_results,
                    args.per_source,
                )
            )
        ):
            parser.error(
                "--claim-controls requires development case IDs and a new local output file"
            )
        offline_claim_controls(args)
        sys.exit(0)
    if args.case_id and (
        args.chat or args.review or args.grades or (args.live and not args.pipeline)
    ):
        parser.error("--case-id requires a saved retrieval summary or a live context-only run")
    if args.stage_results and not args.grades:
        parser.error("--stage-results requires --grades")
    if args.resume and not (args.chat and args.live):
        parser.error("--resume requires --chat --live")
    if args.per_source is not None and (
        not args.chat or args.split != "development" or args.per_source < 1
    ):
        parser.error("--per-source is for development chat runs only")
    if args.grades:
        if args.live or args.review or args.chat or args.pipeline:
            parser.error("--grades is an independent offline scoring operation")
        summarize_grades(args)
    elif args.review:
        if args.live or args.start < 0 or args.count < 1:
            parser.error("Review requires saved predictions and a positive page size")
        review(args)
    elif args.chat:
        if args.pipeline:
            parser.error("--chat runs independently of --pipeline")
        if not args.live:
            summarize_chat(args.output)
            sys.exit(0)
        with asyncio.Runner(
            loop_factory=asyncio.SelectorEventLoop if sys.platform == "win32" else None
        ) as runner:
            runner.run(live_chat(args))
    elif args.pipeline:
        if not args.live:
            parser.error("--pipeline requires --live for read-only retrieval and reranking")
        asyncio.run(pipeline(args))
    else:
        if args.live:
            run(args)
        summarize(args.output, args.archive, args.split, args.case_id)
