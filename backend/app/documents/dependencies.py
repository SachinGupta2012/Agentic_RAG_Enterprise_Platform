"""Cached runtime dependencies for document RAG."""

from functools import lru_cache

from app.core.config import get_document_settings, get_settings
from app.documents.answering import DocumentAnswerService
from app.documents.cache import ValkeyRerankCache
from app.documents.reranking import JinaReranker
from app.documents.retrieval import DocumentRetriever
from app.documents.store import QdrantDocumentStore
from app.generation.dependencies import get_response_service


@lru_cache(maxsize=1)
def get_document_store() -> QdrantDocumentStore:
    return QdrantDocumentStore(get_settings(), get_document_settings())


@lru_cache(maxsize=1)
def get_valkey_rerank_cache() -> ValkeyRerankCache | None:
    settings = get_document_settings()
    if not settings.valkey_url_value:
        return None
    return ValkeyRerankCache(
        settings.valkey_url_value,
        key_prefix=settings.valkey_key_prefix,
        socket_timeout_seconds=settings.valkey_socket_timeout_seconds,
    )


@lru_cache(maxsize=1)
def get_document_retriever() -> DocumentRetriever:
    document_settings = get_document_settings()
    store = get_document_store()
    return DocumentRetriever(
        store,
        JinaReranker(document_settings, shared_cache=get_valkey_rerank_cache()),
        document_settings,
    )


@lru_cache(maxsize=1)
def get_document_answer_service() -> DocumentAnswerService:
    document_settings = get_document_settings()
    response_service = get_response_service()
    return DocumentAnswerService(
        get_document_retriever(),
        response_service.settings,
        response_service.clients,
        document_settings,
    )
