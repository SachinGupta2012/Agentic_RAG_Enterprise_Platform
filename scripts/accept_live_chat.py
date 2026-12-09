"""Live acceptance from operator-supplied JSONL on stdin. Never loads a saved cohort."""

import argparse
import asyncio
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

from compare_live_chat import run
from summarize_live_chat import series


def metrics(case, record):
    result = record["result"]
    counts = result.get("counters", {})
    sent = counts.get("llm_http_attempts", 0)
    response = result.get("response") or {}
    progress = [s["ms"] for s in record["spans_ms"] if s["name"] == "persistence.progress"]
    summary = {
        "id": case["id"],
        "run": record["run"],
        "status": record["status"],
        "outcome": result.get("outcome"),
        "reason": result.get("reason"),
        "workflow_ms": result.get("total_latency_ms"),
        "recovery": counts.get("investigations", 0),
        "retrievals": counts.get("retrievals", 0),
        "http": sent,
        "reserved": counts.get("tokens_reserved"),
        "reported_tokens": counts.get("reported_tokens", 0),
        "usage_records": counts.get("usage_reports", 0),
        "progress_ms": sum(progress) if progress else None,
        "progress_writes": len(progress),
        **{
            key: next((s["ms"] for s in record["spans_ms"] if s["name"] == name), None)
            for key, name in (
                ("reservation_ms", "persistence.begin"),
                ("finish_ms", "persistence.finish"),
            )
        },
        **record["timing"],
    }
    # Review only the delivered answer and exact quotes associated with its claims.
    sources = {s["source_id"]: s for s in response.get("sources", [])}
    evidence = [
        [(sources[e["source_id"]]["source_record_id"], e["quote"]) for e in c["evidence"]]
        for c in response.get("claims", [])
    ]
    print(
        json.dumps(
            {
                "measurement": summary,
                "answer": response.get("answer") or result.get("handoff_summary"),
                "cited_quotes": evidence,
                "rejected_claims": dict(
                    Counter(
                        reason
                        for attempt in record["attempts"]
                        for _, reason in attempt.get("rejected_claims", [])
                    )
                ),
                "coverage": record.get("coverage_probes", []),
            }
        ),
        flush=True,
    )
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    cases = [json.loads(line) for line in sys.stdin if line.strip()]
    groups = defaultdict(list)

    def observe(case, record):
        groups[case["group"]].append(metrics(case, record))

    with asyncio.Runner(
        loop_factory=asyncio.SelectorEventLoop if sys.platform == "win32" else None
    ) as runner:
        runner.run(run(args.output, 0, supplied_cases=cases, observe=observe))
    for group, items in groups.items():
        print(
            json.dumps(
                {
                    "group": group,
                    "n": len(items),
                    "outcomes": Counter(i["outcome"] for i in items),
                    "reasons": Counter(i["reason"] for i in items),
                    "totals": {
                        k: sum(i[k] for i in items)
                        for k in (
                            "recovery",
                            "retrievals",
                            "http",
                            "reported_tokens",
                            "usage_records",
                        )
                    },
                    "series": {
                        k: series([i[k] for i in items if i.get(k) is not None])
                        for k in (
                            "workflow_ms",
                            "progress_ms",
                            "progress_writes",
                            "reservation_ms",
                            "finish_ms",
                            "first_event_ms",
                            "first_workflow_event_ms",
                            "first_answer_ms",
                            "delivery_ms",
                            "reserved",
                        )
                    },
                }
            ),
            flush=True,
        )


if __name__ == "__main__":
    main()
