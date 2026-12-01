"""Build a frozen, non-evaluation document retrieval packet for human review."""

from __future__ import annotations

import argparse
import json
from datetime import UTC, datetime
from pathlib import Path

from app.core.config import get_document_settings, get_settings
from app.documents.cache import ValkeyRerankCache
from app.documents.reranking import JinaReranker
from app.documents.retrieval import DocumentRetriever
from app.documents.schemas import DocumentSearchRequest
from app.documents.store import QdrantDocumentStore

PILOT_QUERIES = (
    ("D01", "What components run on the Kubernetes master?", "architecture.pptx"),
    ("D02", "What role does kube-apiserver perform?", "architecture.pptx"),
    ("D03", "Which restart policy should a Kubernetes Job use?", "cronjobs.docx"),
    ("D04", "How do completions and parallelism differ for Kubernetes Jobs?", "cronjobs.docx"),
    ("D05", "How is a Kubernetes CronJob schedule configured?", "cronjobs.docx"),
    ("D06", "How can I create a Databricks job with the CLI?", "job_management.html"),
    ("D07", "How can I run a Databricks job with the Python SDK?", "job_management.html"),
    ("D08", "Which command shows Kubernetes Job status?", "monitor_job.docx"),
    ("D09", "How can I inspect Kubernetes Job details and logs?", "monitor_job.docx"),
    (
        "D10",
        "How does the parallel work queue pattern process work items?",
        "parallel_work_queue.txt",
    ),
    ("D11", "How does a Horizontal Pod Autoscaler work?", "pods_autoscale.html"),
    ("D12", "What steps create and test a Kubernetes HPA?", "pods_autoscale.html"),
    ("D13", "What is a Vertical Pod Autoscaler?", "pods_autoscale.html"),
    ("D14", "What is the administrator password?", None),
    (
        "D15",
        "Compare Kubernetes Job monitoring with Databricks job management.",
        "monitor_job.docx|job_management.html",
    ),
)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="Acknowledge external search calls.")
    parser.add_argument("--collection", default="support_documents_v2")
    parser.add_argument("--top-k", type=int, default=5)
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("data/semantic_review/document_retrieval_pilot.json"),
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if not args.live:
        raise SystemExit("Pass --live to authorize Qdrant, Jina, and Valkey calls.")
    runtime = get_settings()
    settings = get_document_settings().model_copy(update={"collection": args.collection})
    cache = (
        ValkeyRerankCache(
            settings.valkey_url_value,
            key_prefix=settings.valkey_key_prefix,
            socket_timeout_seconds=settings.valkey_socket_timeout_seconds,
        )
        if settings.valkey_url_value
        else None
    )
    store = QdrantDocumentStore(runtime, settings)
    retriever = DocumentRetriever(
        store,
        JinaReranker(settings, shared_cache=cache),
        settings,
    )
    cases: list[dict[str, object]] = []
    try:
        for case_id, query, expected_source_hint in PILOT_QUERIES:
            response = retriever.search(DocumentSearchRequest(query=query, top_k=args.top_k))
            cases.append(
                {
                    "case_id": case_id,
                    "query": query,
                    "expected_source_hint": expected_source_hint,
                    "human_review": {
                        "candidate_relevance": {},
                        "best_citation": None,
                        "should_answer": None,
                        "notes": None,
                    },
                    "latency_ms": response.latency_ms,
                    "candidates": [hit.model_dump(mode="json") for hit in response.hits],
                }
            )
    finally:
        store.close()
    packet = {
        "packet_version": "document-retrieval-review-v1",
        "created_at": datetime.now(UTC).isoformat(),
        "collection": args.collection,
        "top_k": args.top_k,
        "label_scale": {"0": "not relevant", "1": "partially relevant", "2": "strong"},
        "frozen_before_review": True,
        "uses_evaluation_data": False,
        "cases": cases,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(packet, indent=2), encoding="utf-8")
    print(
        json.dumps(
            {
                "output": str(args.output),
                "cases": len(cases),
                "collection": args.collection,
                "top_sources": [
                    {
                        "case_id": case["case_id"],
                        "source": (case["candidates"][0]["source"] if case["candidates"] else None),
                    }
                    for case in cases
                ],
            },
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
