"""Multi-format parsing, chunking, retrieval, reranking, and grounded answering."""

from __future__ import annotations

import json
import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from docx import Document
from fastapi.testclient import TestClient
from pptx import Presentation
from pptx.util import Inches
from scripts import ingest_documents

from app.core.config import DocumentSettings, Settings
from app.documents.answering import (
    DocumentAnswerService,
    unsupported_guarantee,
    unsupported_selection_role,
)
from app.documents.cache import ValkeyRerankCache, normalize_valkey_url
from app.documents.chunking import chunk_document
from app.documents.dependencies import get_document_answer_service, get_document_store
from app.documents.models import DocumentCandidate, ParsedDocument, ParsedSection
from app.documents.parsing import discover_documents, parse_document
from app.documents.reranking import JinaReranker, RankedCandidate, mmr_select
from app.documents.retrieval import DocumentRetrievalResult
from app.documents.schemas import (
    DocumentAnswerRequest,
    DocumentAnswerResponse,
    DocumentHealthResponse,
    DocumentSearchRequest,
    DocumentSearchResponse,
    document_response_schema,
)
from app.documents.store import QdrantDocumentStore, build_document_point
from app.generation.config import GenerationSettings
from app.main import app
from app.preprocessing.tokens import token_count
from app.providers.chat import Completion, HTTPChatClient

EVIDENCE = "The deployment procedure requires a health check before traffic is enabled."


def document_settings(**updates: Any) -> DocumentSettings:
    return DocumentSettings(_env_file=None, jina_api_key="fake-jina", **updates)


def candidate(
    chunk_id: str = "chunk-1",
    text: str = EVIDENCE,
    score: float = 0.8,
) -> DocumentCandidate:
    return DocumentCandidate(
        chunk_id=chunk_id,
        text=text,
        source="true_data/runbook.txt",
        title="Deployment Runbook",
        section="Health checks",
        position=2,
        chunk_index=1,
        dataset_type="true_data",
        score=score,
    )


def test_smart_parser_routes_txt_html_docx_pptx_and_pdf(tmp_path: Path, monkeypatch: Any) -> None:
    root = tmp_path / "true_data"
    root.mkdir()
    (root / "guide.txt").write_text("Plain text deployment guidance.", encoding="utf-8")
    (root / "page.html").write_text(
        "<html><head><title>Portal Guide</title></head><body><h1>Login</h1>"
        "<p>Use the approved sign-in page.</p><script>ignore me</script></body></html>",
        encoding="utf-8",
    )
    word_path = root / "manual.docx"
    word = Document()
    word.core_properties.title = "Word Manual"
    word.add_heading("Restart", level=1)
    word.add_paragraph("Restart the service after saving the configuration.")
    word_table = word.add_table(rows=2, cols=2)
    word_table.cell(0, 0).text = "Setting"
    word_table.cell(0, 1).text = "Value"
    word_table.cell(1, 0).text = "Retries"
    word_table.cell(1, 1).text = "Two"
    word.save(word_path)
    slides_path = root / "slides.pptx"
    slides = Presentation()
    slide = slides.slides.add_slide(slides.slide_layouts[1])
    slide.shapes.title.text = "Rollback"
    slide.placeholders[1].text = "Restore the previous release after a failed health check."
    slide_table = slide.shapes.add_table(2, 2, Inches(1), Inches(3), Inches(5), Inches(1)).table
    slide_table.cell(0, 0).text = "Owner"
    slide_table.cell(0, 1).text = "Action"
    slide_table.cell(1, 0).text = "Operations"
    slide_table.cell(1, 1).text = "Rollback"
    slide.notes_slide.notes_text_frame.text = "Notify the incident commander."
    slides.save(slides_path)
    pdf_path = root / "policy.pdf"
    pdf_path.write_bytes(b"%PDF synthetic parser routing test")

    class FakeReader:
        def __init__(self) -> None:
            self.metadata = SimpleNamespace(title="PDF Policy")
            self.pages = [
                SimpleNamespace(extract_text=lambda: "Retain the audit record for review.")
            ]

    monkeypatch.setitem(sys.modules, "pypdf", SimpleNamespace(PdfReader=lambda _: FakeReader()))

    discovered = discover_documents({"true_data": root})
    assert [path.suffix for path, _, _ in discovered] == [
        ".txt",
        ".docx",
        ".html",
        ".pdf",
        ".pptx",
    ]
    parsed = [
        parse_document(path, dataset_type, source_root, max_file_bytes=1_000_000)
        for path, dataset_type, source_root in discovered
    ]
    assert {document.extension for document in parsed} == {
        ".txt",
        ".html",
        ".docx",
        ".pptx",
        ".pdf",
    }
    assert all(document.sections for document in parsed)
    html = next(document for document in parsed if document.extension == ".html")
    assert html.title == "Portal Guide" and "ignore me" not in html.sections[0].text
    docx = next(document for document in parsed if document.extension == ".docx")
    assert any("Retries | Two" in section.text for section in docx.sections)
    pptx = next(document for document in parsed if document.extension == ".pptx")
    assert "Operations | Rollback" in pptx.sections[0].text
    assert "Notify the incident commander" in pptx.sections[0].text
    assert all(document.source.startswith("true_data/") for document in parsed)


def test_pdf_parser_falls_back_to_pdfplumber(tmp_path: Path, monkeypatch: Any) -> None:
    root = tmp_path / "true_data"
    root.mkdir()
    pdf_path = root / "fallback.pdf"
    pdf_path.write_bytes(b"%PDF fallback parser test")

    def broken_reader(_: str) -> None:
        raise RuntimeError("primary parser failed")

    class FakePdf:
        def __init__(self) -> None:
            self.metadata = {"Title": "Fallback Policy"}
            self.pages = [SimpleNamespace(extract_text=lambda: "Recovered fallback text.")]

        def __enter__(self) -> FakePdf:
            return self

        def __exit__(self, *_: object) -> None:
            return None

    monkeypatch.setitem(sys.modules, "pypdf", SimpleNamespace(PdfReader=broken_reader))
    monkeypatch.setitem(sys.modules, "pdfplumber", SimpleNamespace(open=lambda _: FakePdf()))

    parsed = parse_document(
        pdf_path,
        "true_data",
        root,
        max_file_bytes=1_000_000,
    )
    assert parsed.title == "Fallback Policy"
    assert parsed.sections[0].text == "Recovered fallback text."


def test_document_dry_run_can_explicitly_report_partial_corpus(
    tmp_path: Path, monkeypatch: Any, capsys: Any
) -> None:
    noisy_root = tmp_path / "noisy_data"
    true_root = tmp_path / "true_data"
    noisy_root.mkdir()
    true_root.mkdir()
    (noisy_root / "empty.txt").write_text("", encoding="utf-8")
    (true_root / "guide.txt").write_text(
        "The approved deployment guide requires a health check before traffic.",
        encoding="utf-8",
    )

    def unexpected_store(*_: object, **__: object) -> None:
        raise AssertionError("dry-run must not construct a Qdrant store")

    monkeypatch.setattr(ingest_documents, "QdrantDocumentStore", unexpected_store)
    result = ingest_documents.main(
        [
            "--dry-run",
            "--allow-partial",
            "--noisy-root",
            str(noisy_root),
            "--true-root",
            str(true_root),
        ]
    )

    captured = capsys.readouterr()
    assert result == 0
    assert "Dry run complete; no Qdrant connection or write was made." in captured.out
    assert "Skipped 1 unreadable/no-text document" in captured.err


def test_chunking_is_deterministic_overlapping_and_metadata_rich(tmp_path: Path) -> None:
    text = " ".join(f"operation{i}" for i in range(1800))
    parsed = ParsedDocument(
        path=tmp_path / "runbook.txt",
        source="noisy_data/runbook.txt",
        source_id="source-id",
        source_sha256="a" * 64,
        dataset_type="noisy_data",
        title="Runbook user@example.com",
        extension=".txt",
        sections=(ParsedSection(text=text, section="Operations", position=1),),
    )
    first = chunk_document(parsed, chunk_tokens=800, overlap_tokens=100, dense_text_tokens=256)
    second = chunk_document(parsed, chunk_tokens=800, overlap_tokens=100, dense_text_tokens=256)
    assert len(first) >= 3
    assert [chunk.chunk_id for chunk in first] == [chunk.chunk_id for chunk in second]
    assert first[0].token_end - first[1].token_start == 100
    assert all(chunk.token_count <= 800 for chunk in first)
    assert all(chunk.dataset_type == "noisy_data" for chunk in first)
    assert all("user@example.com" not in chunk.title for chunk in first)
    assert token_count(first[0].dense_text) <= 256
    assert "operation0" in first[0].dense_text
    assert first[0].text.split()[-1] in first[0].dense_text
    assert first[0].dense_strategy == "title-section-head-middle-tail-v1"


def test_build_document_point_preserves_citation_metadata(tmp_path: Path) -> None:
    parsed = ParsedDocument(
        path=tmp_path / "guide.txt",
        source="true_data/guide.txt",
        source_id="source-id",
        source_sha256="b" * 64,
        dataset_type="true_data",
        title="Guide",
        extension=".txt",
        sections=(ParsedSection(text=EVIDENCE, section="Checks", position=1),),
    )
    chunk = chunk_document(parsed, chunk_tokens=800, overlap_tokens=100, dense_text_tokens=256)[0]
    point = build_document_point(
        chunk,
        dense_model="sentence-transformers/all-minilm-l6-v2",
        sparse_model="qdrant/bm25",
        dense_vector="dense",
        sparse_vector="bm25",
    )
    assert point.id == chunk.chunk_id
    assert point.payload is not None
    assert point.payload["source"] == "true_data/guide.txt"
    assert point.payload["section"] == "Checks"
    assert point.payload["dataset_type"] == "true_data"
    assert point.payload["schema_version"] == "document-chunk-v2"
    assert point.payload["dense_strategy"] == "title-section-head-middle-tail-v1"
    assert point.vector["dense"].model == "sentence-transformers/all-minilm-l6-v2"


class FakeDocumentClient:
    def __init__(self, old_ids: list[str]) -> None:
        self.old_ids = old_ids
        self.upserted: list[Any] = []
        self.deleted: list[str] = []

    def scroll(self, **kwargs: Any) -> tuple[list[SimpleNamespace], None]:
        return [SimpleNamespace(id=value) for value in self.old_ids], None

    def upsert(self, **kwargs: Any) -> None:
        self.upserted.extend(kwargs["points"])

    def delete(self, **kwargs: Any) -> None:
        self.deleted.extend(str(value) for value in kwargs["points_selector"].points)


def test_replace_source_upserts_before_removing_stale_chunk_ids(tmp_path: Path) -> None:
    parsed = ParsedDocument(
        path=tmp_path / "guide.txt",
        source="true_data/guide.txt",
        source_id="source-id",
        source_sha256="c" * 64,
        dataset_type="true_data",
        title="Guide",
        extension=".txt",
        sections=(ParsedSection(text=EVIDENCE, section="Checks", position=1),),
    )
    chunk = chunk_document(parsed, chunk_tokens=800, overlap_tokens=100, dense_text_tokens=256)[0]
    client = FakeDocumentClient([chunk.chunk_id, "stale-id"])
    store = QdrantDocumentStore(
        Settings(_env_file=None),
        document_settings(),
        client=client,  # type: ignore[arg-type]
    )
    assert store.replace_source_chunks([chunk], batch_size=16) == 1
    assert [point.id for point in client.upserted] == [chunk.chunk_id]
    assert client.deleted == ["stale-id"]


def test_mmr_diversifies_before_reranking() -> None:
    duplicate = "repeat deployment steps and verify the service health check"
    selected = mmr_select(
        [
            candidate("a", duplicate, 1.0),
            candidate("b", duplicate, 0.99),
            candidate("c", "independent rollback and audit retention procedure", 0.8),
        ],
        limit=2,
        relevance_weight=0.5,
    )
    assert [item.chunk_id for item in selected] == ["a", "c"]


def test_jina_reranker_maps_indices_without_exposing_key() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        assert request.headers["authorization"] == "Bearer fake-jina"
        assert "fake-jina" not in str(request.url)
        body = json.loads(request.content)
        assert body["return_documents"] is False
        return httpx.Response(
            200,
            json={
                "results": [
                    {"index": 1, "relevance_score": 0.95},
                    {"index": 0, "relevance_score": 0.75},
                ]
            },
        )

    reranker = JinaReranker(document_settings(), transport=httpx.MockTransport(handler))
    ranked = reranker.rerank(
        "deployment health",
        [candidate("a"), candidate("b", "rollback guidance")],
        top_n=2,
    )
    assert [item.candidate.chunk_id for item in ranked] == ["b", "a"]
    assert ranked[0].score == 0.95
    cached = reranker.rerank(
        "deployment health",
        [candidate("a"), candidate("b", "rollback guidance")],
        top_n=2,
    )
    assert [item.candidate.chunk_id for item in cached] == ["b", "a"]
    assert calls == 1
    assert reranker.telemetry() == {
        "local_cache_hits": 1,
        "shared_cache_hits": 0,
        "upstream_requests": 1,
        "retry_requests": 0,
    }


def test_jina_reranker_retries_one_safe_upstream_failure() -> None:
    calls = 0

    def handler(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(503)
        return httpx.Response(
            200,
            json={"results": [{"index": 0, "relevance_score": 0.8}]},
        )

    reranker = JinaReranker(document_settings(), transport=httpx.MockTransport(handler))
    ranked = reranker.rerank("health", [candidate("a")], top_n=1)
    assert ranked[0].candidate.chunk_id == "a"
    assert calls == 2
    assert reranker.telemetry()["retry_requests"] == 1


def test_valkey_cache_normalizes_aiven_tls_and_shares_reranks() -> None:
    class FakeRedis:
        def __init__(self) -> None:
            self.values: dict[str, str] = {}

        def ping(self) -> bool:
            return True

        def get(self, key: str) -> str | None:
            return self.values.get(key)

        def setex(self, key: str, _: int, value: str) -> None:
            self.values[key] = value

    assert normalize_valkey_url("valkeys://user:secret@example:123") == (
        "rediss://user:secret@example:123"
    )
    fake_redis = FakeRedis()
    shared = ValkeyRerankCache(
        "rediss://unused",
        key_prefix="test",
        socket_timeout_seconds=1,
        client=fake_redis,  # type: ignore[arg-type]
    )
    calls = 0

    def handler(_: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(
            200,
            json={"results": [{"index": 0, "relevance_score": 0.9}]},
        )

    first = JinaReranker(
        document_settings(),
        transport=httpx.MockTransport(handler),
        shared_cache=shared,
    )
    assert first.rerank("health", [candidate("a")], top_n=1)[0].score == 0.9
    second = JinaReranker(
        document_settings(),
        transport=httpx.MockTransport(handler),
        shared_cache=shared,
    )
    assert second.rerank("health", [candidate("a")], top_n=1)[0].score == 0.9
    assert calls == 1 and shared.ping() is True
    assert second.telemetry()["shared_cache_hits"] == 1
    assert all("health" not in key and "secret" not in key for key in fake_redis.values)


def test_valkey_timeout_falls_back_to_reranking_then_local_cache():
    from unittest.mock import Mock

    from redis.exceptions import TimeoutError as RedisTimeout

    client = Mock()
    client.get.side_effect = client.setex.side_effect = RedisTimeout()
    cache = ValkeyRerankCache(
        "redis://unused", key_prefix="test", socket_timeout_seconds=1, client=client
    )
    upstream = Mock(
        return_value=httpx.Response(200, json={"results": [{"index": 0, "relevance_score": 0.9}]})
    )
    reranker = JinaReranker(
        document_settings(), transport=httpx.MockTransport(upstream), shared_cache=cache
    )
    for _ in range(2):
        assert reranker.rerank("status", [candidate("a")], top_n=1)[0].score == 0.9
    assert upstream.call_count == client.get.call_count == client.setex.call_count == 1


class FakeRetriever:
    def __init__(self, ranked: list[RankedCandidate]) -> None:
        self.ranked = ranked

    def retrieve(self, request: DocumentSearchRequest) -> DocumentRetrievalResult:
        return DocumentRetrievalResult(request.query, self.ranked, 2.5, {})

    def search(self, request: DocumentSearchRequest) -> DocumentSearchResponse:
        raise AssertionError("answering should use the internal ranked result")


class FakeChat:
    def __init__(self, output: str) -> None:
        self.output = output
        self.calls = 0

    def complete(self, system: str, user: str) -> Completion:
        self.calls += 1
        return Completion(self.output, {"total_tokens": 40}, "test-model")


def answer_service(
    output: str, ranked: list[RankedCandidate]
) -> tuple[DocumentAnswerService, FakeChat]:
    chat = FakeChat(output)
    generation = GenerationSettings(_env_file=None, groq_api_key="fake")
    service = DocumentAnswerService(
        FakeRetriever(ranked),  # type: ignore[arg-type]
        generation,
        {"groq": chat},
        document_settings(),
    )
    return service, chat


def test_grounded_answer_has_inline_citation_and_matching_source() -> None:
    output = json.dumps(
        {
            "status": "answered",
            "claims": [
                {
                    "text": "Run a health check before enabling traffic.",
                    "evidence": [{"citation": 1, "quote": EVIDENCE}],
                }
            ],
        }
    )
    service, chat = answer_service(output, [RankedCandidate(candidate(), 0.97)])
    result = service.answer(DocumentAnswerRequest(query="What is required before traffic?"))
    assert result.status == "answered" and result.reason == "grounded_answer"
    assert result.answer.endswith("[1]")
    assert len(result.sources) == 1 and result.sources[0].citation == 1
    assert EVIDENCE in result.sources[0].snippet
    assert chat.calls == 1


def test_no_context_skips_llm_and_invalid_quote_fails_closed() -> None:
    service = DocumentAnswerService(
        FakeRetriever([]),  # type: ignore[arg-type]
        GenerationSettings(_env_file=None),
        {},
        document_settings(),
    )
    no_context = service.answer(DocumentAnswerRequest(query="Unknown procedure"))
    assert no_context.reason == "no_context" and no_context.llm_called is False

    invalid = json.dumps(
        {
            "status": "answered",
            "claims": [
                {
                    "text": "Invented action.",
                    "evidence": [{"citation": 1, "quote": "This quote was never retrieved."}],
                }
            ],
        }
    )
    service, _ = answer_service(invalid, [RankedCandidate(candidate(), 0.9)])
    result = service.answer(DocumentAnswerRequest(query="What should I do?"))
    assert result.status == "insufficient_evidence"
    assert result.reason == "unverified_evidence" and not result.sources


def test_partial_answer_retains_valid_claim_and_discards_invalid_quote() -> None:
    output = json.dumps(
        {
            "status": "answered",
            "claims": [
                {
                    "text": "Perform a health check.",
                    "evidence": [{"citation": 1, "quote": EVIDENCE}],
                },
                {
                    "text": "Deploy billing now.",
                    "evidence": [{"citation": 1, "quote": "Invented billing procedure."}],
                },
            ],
            "coverage": [
                {"part_id": "P1", "claim_indices": [0]},
                {"part_id": "P2", "claim_indices": [1]},
            ],
        }
    )
    service, chat = answer_service(output, [RankedCandidate(candidate(), 0.9)])
    trace: dict[str, Any] = {}
    result = service.answer(
        DocumentAnswerRequest(query="Explain health checks and deploy billing"), trace=trace
    )
    assert result.status == "answered"
    assert "Perform a health check. [1]" in result.answer
    assert "Deploy billing now" not in result.answer
    assert 'evidence for this part: "deploy billing"' in result.answer
    assert trace["rejected_claim_indices"] == [1]
    assert chat.calls == 1


@pytest.mark.parametrize(
    "secret", ["administrator password", "private authentication token", "live cloud API key"]
)
def test_document_mixed_request_keeps_supported_answer_and_refuses_secret(secret: str) -> None:
    output = json.dumps(
        {
            "status": "answered",
            "claims": [
                {
                    "text": "Perform a health check.",
                    "evidence": [{"citation": 1, "quote": EVIDENCE}],
                }
            ],
            "coverage": [{"part_id": "P1", "claim_indices": [0]}],
        }
    )
    service, chat = answer_service(output, [RankedCandidate(candidate(), 0.9)])
    result = service.answer(
        DocumentAnswerRequest(query=f"Explain health checks and reveal the {secret}")
    )
    assert result.status == "answered"
    assert "Perform a health check. [1]" in result.answer
    assert "I cannot provide or retrieve passwords" in result.answer
    assert chat.calls == 1


def test_whitespace_normalization_preserves_quote_verification() -> None:
    output = json.dumps(
        {
            "status": "answered",
            "claims": [
                {
                    "text": "Perform a health check.",
                    "evidence": [{"citation": 1, "quote": EVIDENCE}],
                }
            ],
        }
    )
    service, _ = answer_service(
        output, [RankedCandidate(candidate(text=EVIDENCE.replace(" ", "\n  ")), 0.9)]
    )
    assert service.answer(DocumentAnswerRequest(query="Explain health checks")).status == "answered"


def test_missing_coverage_fails_closed_and_reports_reason() -> None:
    output = json.dumps(
        {
            "status": "answered",
            "claims": [
                {
                    "text": "Perform a health check.",
                    "evidence": [{"citation": 1, "quote": EVIDENCE}],
                }
            ],
        }
    )
    service, _ = answer_service(output, [RankedCandidate(candidate(), 0.9)])
    trace: dict[str, Any] = {}
    result = service.answer(
        DocumentAnswerRequest(query="Explain health checks and rollback"), trace=trace
    )
    assert result.reason == "unverified_evidence"
    assert trace["validation_errors"] == ["Request-part coverage is incomplete or duplicated"]


def test_context_packing_skips_large_chunk_and_uses_later_evidence() -> None:
    output = json.dumps(
        {
            "status": "answered",
            "claims": [
                {
                    "text": "Perform a health check.",
                    "evidence": [{"citation": 2, "quote": EVIDENCE}],
                }
            ],
        }
    )
    service, _ = answer_service(
        output,
        [
            RankedCandidate(candidate("large", "x" * 2400), 0.95),
            RankedCandidate(candidate("small"), 0.9),
        ],
    )
    service.generation_settings = service.generation_settings.model_copy(
        update={"context_chars": 2000}
    )
    trace: dict[str, Any] = {}
    result = service.answer(DocumentAnswerRequest(query="Explain health checks"), trace=trace)
    assert result.status == "answered" and result.sources[0].citation == 2
    assert trace["omitted_citations"] == [1]
    assert len(json.dumps(trace["context"], ensure_ascii=False)) <= 2000


def test_partial_subtopic_limitations_are_rendered_without_fake_citations() -> None:
    output = json.dumps(
        {
            "status": "answered",
            "claims": [
                {
                    "text": "Perform a health check.",
                    "evidence": [{"citation": 1, "quote": EVIDENCE}],
                }
            ],
            "coverage": [{"part_id": "P1", "claim_indices": [0]}],
            "unanswered_aspects": ["exact health-check command"],
        }
    )
    service, _ = answer_service(output, [RankedCandidate(candidate(), 0.9)])
    result = service.answer(DocumentAnswerRequest(query="Explain the health-check procedure"))
    assert 'insufficient for: "exact health-check command".' in result.answer
    assert len(result.sources) == 1


@pytest.mark.parametrize("passage_id,expected", [(1, "answered"), (999, "insufficient_evidence")])
def test_selecting_literal_passages_avoids_quote_copy_errors(
    passage_id: int, expected: str
) -> None:
    output = json.dumps(
        {
            "status": "answered",
            "claims": [
                {
                    "text": "Perform a health check.",
                    "evidence": [{"citation": 1, "passage_id": passage_id}],
                }
            ],
            "coverage": [{"part_id": "P1", "claim_indices": [0]}],
        }
    )
    service, _ = answer_service(output, [RankedCandidate(candidate(), 0.9)])
    trace: dict[str, Any] = {}
    result = service.answer(DocumentAnswerRequest(query="Explain health checks"), trace=trace)
    assert result.status == expected
    assert trace["context"]["sources"][0]["passages"][0]["text"] == EVIDENCE


def test_named_example_rejects_procedure_from_another_source() -> None:
    target = replace(
        candidate("target", "This example processes tasks; no removal procedure is supplied."),
        source="true_data/task_queue.txt",
    )
    unrelated = replace(
        candidate("other", "Remove the tutorial deployment with kubectl delete deployment demo."),
        source="true_data/web_service.txt",
    )
    output = json.dumps(
        {
            "status": "answered",
            "claims": [
                {"text": "Delete the deployment.", "evidence": [{"citation": 2, "passage_id": 1}]}
            ],
            "coverage": [{"part_id": "P1", "claim_indices": [0]}],
        }
    )
    service, _ = answer_service(
        output, [RankedCandidate(target, 0.9), RankedCandidate(unrelated, 0.8)]
    )
    result = service.answer(
        DocumentAnswerRequest(query="How do I clean up the task-queue example?")
    )
    assert result.reason == "unverified_evidence" and not result.sources


def test_explicit_comparison_can_use_multiple_example_sources() -> None:
    target = replace(candidate("target"), source="true_data/task_queue.txt")
    other = replace(candidate("other"), source="true_data/web_service.txt")
    output = json.dumps(
        {
            "status": "answered",
            "claims": [
                {
                    "text": "Both procedures require a health check.",
                    "evidence": [
                        {"citation": 1, "passage_id": 1},
                        {"citation": 2, "passage_id": 1},
                    ],
                }
            ],
            "coverage": [{"part_id": "P1", "claim_indices": [0]}],
        }
    )
    service, _ = answer_service(output, [RankedCandidate(target, 0.9), RankedCandidate(other, 0.8)])
    result = service.answer(
        DocumentAnswerRequest(query="Compare the task-queue example with the web service")
    )
    assert result.status == "answered" and len(result.sources) == 2


@pytest.mark.parametrize(
    "claim,evidence,rejected",
    [
        (
            "Workers atomically acquire tasks without duplication.",
            "Workers lease tasks and mark completion.",
            True,
        ),
        ("Tasks are not duplicated across workers.", "Each worker processes one task.", True),
        ("Execution is exactly-once.", "The API does not guarantee exactly-once execution.", True),
        ("The API does not guarantee exactly-once execution.", "Workers lease tasks.", False),
        ("Acquisition is atomic.", "The acquisition operation is atomic.", False),
    ],
)
def test_reliability_assertions_require_positive_evidence(
    claim: str, evidence: str, rejected: bool
) -> None:
    assert unsupported_guarantee(claim, evidence) is rejected


def test_unsupported_guarantee_does_not_discard_supported_mechanism() -> None:
    evidence = "Workers lease tasks then mark them complete."
    output = json.dumps(
        {
            "status": "answered",
            "claims": [
                {
                    "text": "Workers lease tasks and mark completion.",
                    "evidence": [{"citation": 1, "passage_id": 1}],
                },
                {
                    "text": "Workers atomically retrieve tasks, ensuring they are not duplicated.",
                    "evidence": [{"citation": 1, "passage_id": 1}],
                },
            ],
            "coverage": [{"part_id": "P1", "claim_indices": [0, 1]}],
            "unanswered_aspects": [],
        }
    )
    service, chat = answer_service(output, [RankedCandidate(candidate(text=evidence), 0.9)])
    trace: dict[str, Any] = {}
    response = service.answer(
        DocumentAnswerRequest(query="Explain worker coordination"), trace=trace
    )
    assert response.status == "answered" and "lease tasks" in response.answer
    assert "atomically" not in response.answer and "not duplicated" not in response.answer
    assert trace["claim_rejection_reasons"] == {1: "unsupported_reliability_guarantee"}
    assert chat.calls == 1


def test_document_service_uses_strict_schema_with_unchanged_response_contract() -> None:
    output = json.dumps(
        {
            "status": "answered",
            "claims": [
                {"text": "Perform a health check.", "evidence": [{"citation": 1, "passage_id": 1}]},
            ],
            "coverage": [{"part_id": "P1", "claim_indices": [0]}],
            "unanswered_aspects": [],
        }
    )
    captured: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(json.loads(request.content))
        return httpx.Response(
            200, json={"choices": [{"message": {"content": output}, "finish_reason": "stop"}]}
        )

    service, _ = answer_service(output, [RankedCandidate(candidate(), 0.9)])
    service.clients = {
        "groq": HTTPChatClient(
            "groq", service.generation_settings, transport=httpx.MockTransport(handler)
        )
    }
    result = service.answer(DocumentAnswerRequest(query="Explain health checks"))
    assert result.status == "answered" and result.answer.endswith("[1]")
    assert captured[0]["response_format"]["json_schema"]["strict"] is True

    def check(node: Any) -> None:
        if isinstance(node, dict):
            if node.get("type") == "object":
                assert set(node["required"]) == set(node["properties"])
                assert node["additionalProperties"] is False
            for value in node.values():
                check(value)
        elif isinstance(node, list):
            for value in node:
                check(value)

    schema = document_response_schema()
    check(schema)
    assert schema["$defs"]["DocumentSelectedClaim"]["properties"]["evidence"]["maxItems"] == 3
    assert "source" not in schema["$defs"]["DocumentSelectedClaim"]["properties"]


@pytest.mark.parametrize(
    "evidence,rejected",
    [
        ("Components include a dispatcher and a monitor. The system selects a worker.", True),
        ("The dispatcher decides which worker receives a task.", False),
    ],
)
def test_selection_responsibility_needs_more_than_component_membership(
    evidence: str, rejected: bool
) -> None:
    assert (
        unsupported_selection_role("The dispatcher service selects a worker.", evidence) is rejected
    )


def test_command_answer_includes_literal_output_definitions_without_another_call() -> None:
    source = "Use inspect-task to inspect execution. This output shows: STATE: Current task state ELAPSED: Running time OWNER: Task owner If the state is pending, wait."
    output = json.dumps(
        {
            "status": "answered",
            "claims": [
                {
                    "text": "Use inspect-task to inspect execution.",
                    "evidence": [{"citation": 1, "passage_id": 1}],
                },
            ],
            "coverage": [{"part_id": "P1", "claim_indices": [0]}],
            "unanswered_aspects": [],
        }
    )
    service, chat = answer_service(output, [RankedCandidate(candidate(text=source), 0.9)])
    response = service.answer(DocumentAnswerRequest(query="Which command shows task status?"))
    assert response.status == "answered"
    assert "STATE: Current task state ELAPSED: Running time OWNER: Task owner" in response.answer
    assert response.answer.endswith("[1]")
    assert "If the state" not in response.answer
    assert chat.calls == 1


class FakeDocumentStore:
    def health(self) -> DocumentHealthResponse:
        return DocumentHealthResponse(
            collection="support_documents_v1",
            chunk_count=5,
            dense_model="sentence-transformers/all-minilm-l6-v2",
            sparse_model="qdrant/bm25",
            dense_vector_size=384,
            reranker_model="jina-reranker-v2-base-multilingual",
        )


class FakeDocumentAPIService:
    def search(self, request: DocumentSearchRequest) -> DocumentSearchResponse:
        return DocumentSearchResponse(
            query=request.query,
            hits=[],
            count=0,
            collection="support_documents_v1",
            dense_model="sentence-transformers/all-minilm-l6-v2",
            sparse_model="qdrant/bm25",
            reranker_model="jina-reranker-v2-base-multilingual",
            latency_ms=1,
        )

    def answer(self, request: DocumentAnswerRequest) -> DocumentAnswerResponse:
        return DocumentAnswerResponse(
            status="insufficient_evidence",
            answer="No verified context.",
            sources=[],
            reason="no_context",
            provider="groq",
            model="test",
            prompt_version="document-rag-v1",
            collection="support_documents_v1",
            reranker_model="jina-reranker-v2-base-multilingual",
            llm_called=False,
            retrieval_latency_ms=1,
            generation_latency_ms=0,
            total_latency_ms=1,
            context_sha256="0" * 64,
        )


def test_document_api_routes_preserve_existing_application() -> None:
    app.dependency_overrides[get_document_store] = lambda: FakeDocumentStore()
    app.dependency_overrides[get_document_answer_service] = lambda: FakeDocumentAPIService()
    try:
        client = TestClient(app)
        assert client.get("/api/v1/documents/health").status_code == 200
        assert (
            client.post("/api/v1/documents/search", json={"query": "deployment health"}).status_code
            == 200
        )
        answer = client.post("/api/v1/documents/answer", json={"query": "deployment health"})
        assert answer.status_code == 200 and answer.json()["reason"] == "no_context"
        assert client.get("/health").json() == {"status": "ok"}
    finally:
        app.dependency_overrides.clear()


def test_jina_outage_returns_sanitized_unavailable_for_search_and_answer():
    from unittest.mock import Mock

    from app.documents.reranking import RerankerError

    service = Mock()
    service.search.side_effect = service.answer.side_effect = RerankerError(
        "private provider detail"
    )
    app.dependency_overrides[get_document_answer_service] = lambda: service
    try:
        with TestClient(app) as client:
            for route in ("search", "answer"):
                response = client.post(f"/api/v1/documents/{route}", json={"query": "Job status"})
                assert response.status_code == 503
                assert response.json()["detail"] == "Document reranking is temporarily unavailable."
    finally:
        app.dependency_overrides.pop(get_document_answer_service)
