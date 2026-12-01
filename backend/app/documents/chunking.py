"""Deterministic section-aware document chunking with a pinned tokenizer."""

from __future__ import annotations

from uuid import NAMESPACE_URL, uuid5

from app.documents.models import DocumentChunk, ParsedDocument
from app.preprocessing.tokens import token_count, token_prefix, tokenizer
from app.retrieval.pii import redact_pii


def dense_embedding_text(title: str, section: str, text: str, budget: int) -> str:
    """Fit metadata plus head/middle/tail coverage into the MiniLM token budget."""

    instance = tokenizer()
    full = f"Title: {title}\nSection: {section}\n{text}"
    if token_count(full) <= budget:
        return full

    special_tokens = instance.num_special_tokens_to_add(False)
    content_budget = budget - special_tokens
    if content_budget < 8:
        raise ValueError("Dense token budget is too small for structured coverage")

    metadata_budget = min(64, max(8, budget // 3))
    metadata = token_prefix(f"Title: {title}\nSection: {section}", metadata_budget).text
    metadata_ids = instance.encode(metadata, add_special_tokens=False).ids
    separator_ids = instance.encode(" [segment] ", add_special_tokens=False).ids
    body_ids = instance.encode(text, add_special_tokens=False).ids
    available = content_budget - len(metadata_ids) - (2 * len(separator_ids))
    if available < 3:
        return token_prefix(full, budget).text
    if len(body_ids) <= available:
        combined = instance.decode([*metadata_ids, *body_ids], skip_special_tokens=True).strip()
        return token_prefix(combined, budget).text

    head_size = max(1, available // 2)
    middle_size = max(1, available // 4)
    tail_size = max(1, available - head_size - middle_size)
    while True:
        middle_start = min(
            max(head_size, (len(body_ids) - middle_size) // 2),
            max(head_size, len(body_ids) - tail_size - middle_size),
        )
        covered = "\n".join(
            [
                metadata,
                instance.decode(body_ids[:head_size], skip_special_tokens=True).strip(),
                "[middle]",
                instance.decode(
                    body_ids[middle_start : middle_start + middle_size],
                    skip_special_tokens=True,
                ).strip(),
                "[tail]",
                instance.decode(body_ids[-tail_size:], skip_special_tokens=True).strip(),
            ]
        )
        measured = token_count(covered)
        if measured <= budget:
            return covered
        excess = measured - budget
        sizes = [head_size, middle_size, tail_size]
        largest = max(range(3), key=sizes.__getitem__)
        sizes[largest] = max(1, sizes[largest] - excess)
        if sizes == [head_size, middle_size, tail_size]:
            return token_prefix(full, budget).text
        head_size, middle_size, tail_size = sizes


def chunk_document(
    document: ParsedDocument,
    *,
    chunk_tokens: int,
    overlap_tokens: int,
    dense_text_tokens: int,
) -> list[DocumentChunk]:
    """Chunk each logical section while preserving source and position metadata."""

    if chunk_tokens < 4:
        raise ValueError("chunk_tokens must leave room for content and special tokens")
    if overlap_tokens < 0 or overlap_tokens >= chunk_tokens:
        raise ValueError("overlap_tokens must be non-negative and smaller than chunk_tokens")

    instance = tokenizer()
    content_capacity = chunk_tokens - instance.num_special_tokens_to_add(False)
    step = content_capacity - overlap_tokens
    if step < 1:
        raise ValueError("overlap leaves no forward chunk progress")

    chunks: list[DocumentChunk] = []
    chunk_index = 0
    safe_title = redact_pii(document.title)[0]
    for section in document.sections:
        safe_section = redact_pii(section.section)[0]
        safe_text, redactions = redact_pii(section.text)
        encoded = instance.encode(safe_text, add_special_tokens=False)
        if not encoded.ids:
            continue
        for start in range(0, len(encoded.ids), step):
            end = min(start + content_capacity, len(encoded.ids))
            offsets = encoded.offsets[start:end]
            if not offsets:
                break
            text = safe_text[offsets[0][0] : offsets[-1][1]].strip()
            if not text:
                if end >= len(encoded.ids):
                    break
                continue
            chunk_index += 1
            dense_text = dense_embedding_text(
                safe_title,
                safe_section,
                text,
                dense_text_tokens,
            )
            identity = (
                f"{document.source_id}:{document.source_sha256}:{section.position}:{start}:{end}"
            )
            chunks.append(
                DocumentChunk(
                    chunk_id=str(uuid5(NAMESPACE_URL, identity)),
                    source_id=document.source_id,
                    source_sha256=document.source_sha256,
                    source=document.source,
                    title=safe_title,
                    section=safe_section,
                    position=section.position,
                    chunk_index=chunk_index,
                    token_start=start,
                    token_end=end,
                    token_count=token_count(text),
                    dataset_type=document.dataset_type,
                    extension=document.extension,
                    text=text,
                    dense_text=dense_text,
                    pii_redactions=redactions,
                )
            )
            if end >= len(encoded.ids):
                break
    return chunks
