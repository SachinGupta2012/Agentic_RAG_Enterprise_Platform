"""Summarize the fixed cohort; quality grades come from explicit citation review."""

import json
import math
from collections import Counter
from pathlib import Path
from statistics import mean, median

from compare_live_chat import ROOT, rows


def series(values):
    ordered = sorted(values)
    if not ordered:
        return {"n": 0}
    return {
        "n": len(ordered),
        "mean": round(mean(ordered), 2),
        "median": round(median(ordered), 2),
        "p95": round(ordered[math.ceil(0.95 * len(ordered)) - 1], 2),
        "max": round(max(ordered), 2),
    }


def index(path: Path):
    records = rows(path)
    indexed = {row["id"]: row for row in records}
    if len(indexed) != len(records):
        raise ValueError(f"Duplicate IDs in {path.name}")
    return indexed


def summarize():
    baseline = index(ROOT / "baseline.jsonl")
    historical = index(ROOT / "historical.jsonl")
    candidate = index(ROOT / "final.jsonl")
    judgments = index(ROOT / "review.jsonl")
    controls = index(ROOT / "regressions.jsonl")
    if not (
        baseline.keys() == historical.keys()
        and baseline.keys() | controls.keys() == candidate.keys() == judgments.keys()
    ):
        raise ValueError(
            "Each original question and control requires exactly one result and review"
        )
    for key, case in candidate.items():
        if judgments[key]["run"] != case["run"]:
            raise ValueError(f"Judgment has the wrong run ID for {key}")
    cases = [candidate[key] for key in baseline]
    old = [historical[key] for key in baseline]
    stats = {}
    for name, results, counters, latency, grades in [
        (
            "baseline",
            old,
            [r["counters"] for r in old],
            [r["baseline_ms"] for r in baseline.values()],
            [r["provisional_verdict"] for r in baseline.values()],
        ),
        (
            "candidate",
            [r["result"] for r in cases],
            [r["result"]["counters"] for r in cases],
            [r["result"]["total_latency_ms"] for r in cases],
            [judgments[k]["grade"] for k in baseline],
        ),
    ]:
        stats[name] = {
            "n": len(results),
            "quality": Counter(grades),
            "outcome": Counter(r["outcome"] for r in results),
            "reason": Counter(r["reason"] for r in results),
            "workflow_ms": series(latency),
            "entered_investigation": sum(c["investigations"] > 0 for c in counters),
            "retrievals": sum(c["retrievals"] for c in counters),
            "llm_http_attempts": sum(c["llm_http_attempts"] for c in counters),
            "reserved_tokens": series(c["tokens_reserved"] for c in counters),
        }
    stats["baseline"]["workflow_minus_displayed_nodes_ms"] = series(
        baseline[r["id"]]["baseline_ms"] - sum(e["duration_ms"] for e in r["graph_events"])
        for r in old
    )
    stats["candidate"]["workflow_minus_displayed_nodes_ms"] = series(
        r["result"]["total_latency_ms"] - sum(e["duration_ms"] for e in r["result"]["events"])
        for r in cases
    )
    for name, events in [
        ("baseline", [e for r in old for e in r["graph_events"]]),
        ("candidate", [e for r in cases for e in r["result"]["events"]]),
    ]:
        usage = [
            e["draft_usage"]["total_tokens"]
            for e in events
            if e["node"] == "resolution"
            and e.get("draft_usage", {}).get("total_tokens") is not None
        ]
        stats[name]["usage_from_resolution_events"] = {
            "reports": len(usage),
            "reported_tokens": sum(usage),
        }
    stats["candidate"]["provider_usage"] = {
        key: sum(r["result"]["counters"].get(key, 0) for r in cases)
        for key in ["usage_reports", "reported_tokens"]
    }
    stats["candidate"]["http_sse_ms"] = {
        key: series(r["timing"][key] for r in cases if key in r["timing"])
        for key in [
            "headers_ms",
            "first_event_ms",
            "first_workflow_event_ms",
            "first_answer_ms",
            "delivery_ms",
        ]
    }
    stats["candidate"]["durable_progress_ms_per_run"] = series(
        r["result"]["counters"]["progress_observer_ms"] for r in cases
    )
    spans = [s for r in cases for s in r["spans_ms"]]
    stats["candidate"]["spans_ms_per_call"] = {
        name: series(s["ms"] for s in spans if s["name"] == name)
        for name in sorted({s["name"] for s in spans})
    }
    stats["candidate"]["rerank_cache"] = {
        status: series(
            s["ms"] for s in spans if s["name"] == "retrieval.rerank" and s["cache_hit"] is hit
        )
        for status, hit in [("hit", True), ("miss", False)]
    }
    attempts = [attempt for row in cases for attempt in row["attempts"]]
    excerpts = []
    for attempt in attempts:
        texts = []
        for source in attempt["context"]["sources"]:
            if "passages" in source:
                texts.extend(p["text"] for p in source["passages"])
            else:
                texts.append(source["resolution"])
        excerpts.append([" ".join(s.split()) for s in texts if s])
    stats["candidate"]["attempted_contexts"] = {
        "count": len(attempts),
        "serialized_chars": series(
            len(json.dumps(a["context"], ensure_ascii=False)) for a in attempts
        ),
        "source_count": series(len(a["context"]["sources"]) for a in attempts),
        "exact_duplicate_excerpts_within_context": sum(len(t) - len(set(t)) for t in excerpts),
        "same_context_attempts_after_first": sum(
            len(r["attempts"]) - len({a["context_sha256"] for a in r["attempts"]}) for r in cases
        ),
    }
    stats["known_controls"] = Counter(judgments[k]["grade"] for k in controls if k.startswith("Q"))
    stats["unseen_controls"] = Counter(judgments[k]["grade"] for k in controls if k.startswith("U"))
    return stats


if __name__ == "__main__":
    print(json.dumps(summarize(), indent=2))
