"""Explicit live validation for document search, answering, and orchestration."""

from __future__ import annotations

import argparse
import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path

from app.agents.config import OrchestrationSettings
from app.agents.graph import Orchestrator
from app.agents.state import OrchestrationRequest
from app.core.config import get_document_settings, get_settings
from app.documents.answering import DocumentAnswerService
from app.documents.cache import ValkeyRerankCache
from app.documents.reranking import JinaReranker
from app.documents.retrieval import DocumentRetriever
from app.documents.schemas import DocumentAnswerRequest, DocumentSearchRequest
from app.documents.store import QdrantDocumentStore
from app.generation.dependencies import get_response_service
from app.providers.chat import ChatBackend, Completion
from app.retrieval.store import QdrantTicketStore


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="Acknowledge external API calls.")
    parser.add_argument("--collection", default="support_documents_v2")
    parser.add_argument(
        "--query",
        default="According to the monitor job document, how do I monitor a job?",
    )
    parser.add_argument("--top-k", type=int, default=5)
    parser.add_argument(
        "--diagnostic-provider-output",
        action="store_true",
        help="Include raw structured model output in the local validation report.",
    )
    parser.add_argument(
        "--report",
        type=Path,
        default=Path("data/live_document_validation.json"),
    )
    return parser.parse_args()


class RecordingBackend:
    def __init__(self, delegate: ChatBackend) -> None:
        self.delegate = delegate
        self.last_text = ""

    def complete(self, system: str, user: str) -> Completion:
        completion = self.delegate.complete(system, user)
        self.last_text = completion.text
        return completion


async def validate(args: argparse.Namespace) -> dict[str, object]:
    runtime = get_settings()
    document = get_document_settings().model_copy(update={"collection": args.collection})
    generation = get_response_service()
    provider = generation.settings.provider
    recorder = RecordingBackend(generation.clients[provider])
    shared_cache = (
        ValkeyRerankCache(
            document.valkey_url_value,
            key_prefix=document.valkey_key_prefix,
            socket_timeout_seconds=document.valkey_socket_timeout_seconds,
        )
        if document.valkey_url_value
        else None
    )
    store = QdrantDocumentStore(runtime, document)
    ticket_store = QdrantTicketStore(runtime)
    try:
        health = store.health()
        search_retriever = DocumentRetriever(
            store,
            JinaReranker(document, shared_cache=shared_cache),
            document,
        )
        search = search_retriever.search(DocumentSearchRequest(query=args.query, top_k=args.top_k))
        answer_retriever = DocumentRetriever(
            store,
            JinaReranker(document, shared_cache=shared_cache),
            document,
        )
        answer_service = DocumentAnswerService(
            answer_retriever,
            generation.settings,
            {**generation.clients, provider: recorder},
            document,
        )
        answer = answer_service.answer(
            DocumentAnswerRequest(query=args.query, top_k=args.top_k, provider="groq")
        )
        orchestrator = Orchestrator(
            OrchestrationSettings(_env_file=None, enabled=True, knowledge_enabled=False)
        )
        orchestrated, status = await orchestrator.run(
            OrchestrationRequest(query=args.query, provider="groq"),
            ticket_store,
            generation,
            document_retriever=answer_retriever,
        )
        return {
            "created_at": datetime.now(UTC).isoformat(),
            "collection": health.collection,
            "chunk_count": health.chunk_count,
            "dense_vector_size": health.dense_vector_size,
            "valkey_reachable": bool(shared_cache and shared_cache.ping()),
            "search": {
                "count": search.count,
                "retrieval_mode": search.retrieval_mode,
                "latency_ms": search.latency_ms,
                "sources": [
                    {
                        "citation": hit.citation,
                        "source": hit.source,
                        "title": hit.title,
                        "section": hit.section,
                        "position": hit.position,
                        "dataset_type": hit.dataset_type,
                        "rerank_score": hit.rerank_score,
                    }
                    for hit in search.hits
                ],
            },
            "answer": {
                "status": answer.status,
                "reason": answer.reason,
                "answer": answer.answer,
                "provider": answer.provider,
                "model": answer.model,
                "llm_called": answer.llm_called,
                "source_citations": [hit.citation for hit in answer.sources],
                "total_latency_ms": answer.total_latency_ms,
                **(
                    {"diagnostic_provider_output": recorder.last_text}
                    if args.diagnostic_provider_output
                    else {}
                ),
            },
            "orchestration": {
                "http_status": status,
                "outcome": orchestrated.outcome,
                "reason": orchestrated.reason,
                "graph_version": orchestrated.graph_version,
                "retrievals": orchestrated.counters["retrievals"],
                "llm_http_attempts": orchestrated.counters["llm_http_attempts"],
                "collection": (orchestrated.response.collection if orchestrated.response else None),
            },
        }
    finally:
        store.close()
        ticket_store.close()


def main() -> int:
    args = parse_args()
    if not args.live:
        raise SystemExit("Pass --live to authorize Qdrant, Jina, Groq, and Valkey calls.")
    report = asyncio.run(validate(args))
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
