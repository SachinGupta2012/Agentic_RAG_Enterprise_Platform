"""Extension-routed parsers for supported document formats."""

from __future__ import annotations

import hashlib
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from app.documents.models import (
    SUPPORTED_EXTENSIONS,
    DatasetType,
    ParsedDocument,
    ParsedSection,
)


class DocumentParseError(ValueError):
    """A document is unsupported, unsafe, unreadable, or empty."""


def discover_documents(roots: dict[DatasetType, Path]) -> list[tuple[Path, DatasetType, Path]]:
    """Return supported, non-symlink files in deterministic order."""

    discovered: list[tuple[Path, DatasetType, Path]] = []
    for dataset_type, root in roots.items():
        if not root.exists():
            continue
        resolved_root = root.resolve()
        for path in sorted(root.rglob("*"), key=lambda item: item.as_posix().casefold()):
            if path.is_symlink() or not path.is_file():
                continue
            if path.suffix.casefold() in SUPPORTED_EXTENSIONS:
                resolved = path.resolve()
                if not resolved.is_relative_to(resolved_root):
                    raise DocumentParseError(f"Document escapes configured root: {path}")
                discovered.append((resolved, dataset_type, resolved_root))
    return discovered


def parse_document(
    path: Path,
    dataset_type: DatasetType,
    root: Path,
    *,
    max_file_bytes: int,
) -> ParsedDocument:
    """Parse one source through the extension-specific smart parser."""

    resolved = path.resolve()
    resolved_root = root.resolve()
    if not resolved.is_relative_to(resolved_root):
        raise DocumentParseError(f"Document is outside configured root: {path}")
    if resolved.is_symlink() or not resolved.is_file():
        raise DocumentParseError(f"Document is not a regular file: {path}")
    if resolved.stat().st_size > max_file_bytes:
        raise DocumentParseError(f"Document exceeds configured size limit: {path.name}")

    extension = resolved.suffix.casefold()
    if extension not in SUPPORTED_EXTENSIONS:
        raise DocumentParseError(f"Unsupported document extension: {extension or '<none>'}")

    raw = resolved.read_bytes()
    source_sha256 = hashlib.sha256(raw).hexdigest()
    relative = resolved.relative_to(resolved_root).as_posix()
    source = f"{dataset_type}/{relative}"
    source_id = hashlib.sha256(source.casefold().encode()).hexdigest()

    parser = {
        ".pdf": _parse_pdf,
        ".html": _parse_html,
        ".txt": _parse_text,
        ".docx": _parse_docx,
        ".pptx": _parse_pptx,
    }[extension]
    title, sections = parser(resolved)
    cleaned = tuple(
        ParsedSection(
            section.text.replace("\x00", " ").strip(), _normalize(section.section), section.position
        )
        for section in sections
        if _normalize(section.text)
    )
    if not cleaned:
        raise DocumentParseError(f"Document contains no extractable text: {path.name}")

    return ParsedDocument(
        path=resolved,
        source=source,
        source_id=source_id,
        source_sha256=source_sha256,
        dataset_type=dataset_type,
        title=_normalize(title) or resolved.stem,
        extension=extension,
        sections=cleaned,
    )


def _normalize(value: str) -> str:
    return " ".join(value.replace("\x00", " ").split())


def _parse_text(path: Path) -> tuple[str, Iterable[ParsedSection]]:
    raw = path.read_bytes()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("cp1252")
    return path.stem, [ParsedSection(text=text, section=path.stem, position=1)]


def _parse_pdf(path: Path) -> tuple[str, Iterable[ParsedSection]]:
    pypdf_error: Exception | None = None
    try:
        from pypdf import PdfReader
    except ImportError as exc:  # pragma: no cover - installation failure
        raise DocumentParseError("PDF parsing requires the 'documents' dependency extra") from exc
    try:
        reader = PdfReader(str(path))
        metadata: Any = reader.metadata
        title = str(getattr(metadata, "title", "") or path.stem)
        sections = [
            ParsedSection(
                text=page.extract_text() or "",
                section=f"Page {index}",
                position=index,
            )
            for index, page in enumerate(reader.pages, 1)
        ]
        if any(_normalize(section.text) for section in sections):
            return title, sections
    except Exception as exc:
        pypdf_error = exc

    try:
        import pdfplumber
    except ImportError as exc:  # pragma: no cover - installation failure
        if pypdf_error is not None:
            raise DocumentParseError(f"Could not parse PDF: {path.name}") from pypdf_error
        raise DocumentParseError("PDF fallback requires the 'documents' dependency extra") from exc
    try:
        with pdfplumber.open(path) as pdf:
            fallback_title = str((pdf.metadata or {}).get("Title") or path.stem)
            fallback_sections = [
                ParsedSection(
                    text=page.extract_text() or "",
                    section=f"Page {index}",
                    position=index,
                )
                for index, page in enumerate(pdf.pages, 1)
            ]
    except Exception as exc:
        raise DocumentParseError(f"Could not parse PDF: {path.name}") from exc
    return fallback_title, fallback_sections


def _parse_html(path: Path) -> tuple[str, Iterable[ParsedSection]]:
    try:
        from bs4 import BeautifulSoup
    except ImportError as exc:  # pragma: no cover - installation failure
        raise DocumentParseError("HTML parsing requires the 'documents' dependency extra") from exc
    try:
        soup = BeautifulSoup(path.read_bytes(), "html.parser")
        for element in soup(["script", "style", "noscript", "template"]):
            element.decompose()
        title = soup.title.get_text(" ", strip=True) if soup.title else path.stem
        current = title or path.stem
        buffers: list[tuple[str, list[str]]] = [(current, [])]
        for element in soup.find_all(["h1", "h2", "h3", "h4", "h5", "h6", "p", "li", "pre", "td"]):
            text = element.get_text(" ", strip=True)
            if not text:
                continue
            if element.name and element.name.startswith("h"):
                current = text
                buffers.append((current, []))
            else:
                buffers[-1][1].append(text)
        sections = [
            ParsedSection(text="\n".join(lines), section=heading, position=index)
            for index, (heading, lines) in enumerate(buffers, 1)
            if lines
        ]
        if not sections:
            sections = [
                ParsedSection(
                    text=soup.get_text(" ", strip=True), section=title or path.stem, position=1
                )
            ]
    except DocumentParseError:
        raise
    except Exception as exc:
        raise DocumentParseError(f"Could not parse HTML: {path.name}") from exc
    return title, sections


def _parse_docx(path: Path) -> tuple[str, Iterable[ParsedSection]]:
    try:
        from docx import Document
    except ImportError as exc:  # pragma: no cover - installation failure
        raise DocumentParseError("DOCX parsing requires the 'documents' dependency extra") from exc
    try:
        document = Document(str(path))
        title = str(document.core_properties.title or path.stem)
        current = title
        buffers: list[tuple[str, list[str]]] = [(current, [])]
        for paragraph in document.paragraphs:
            text = paragraph.text.strip()
            if not text:
                continue
            style_name = str(getattr(paragraph.style, "name", "") or "")
            if style_name.casefold().startswith("heading"):
                current = text
                buffers.append((current, []))
            else:
                buffers[-1][1].append(text)
        sections = [
            ParsedSection(text="\n".join(lines), section=heading, position=index)
            for index, (heading, lines) in enumerate(buffers, 1)
            if lines
        ]
        for table_index, table in enumerate(document.tables, 1):
            rows = [
                " | ".join(cell.text.strip() for cell in row.cells if cell.text.strip())
                for row in table.rows
            ]
            table_text = "\n".join(row for row in rows if row)
            if table_text:
                sections.append(
                    ParsedSection(
                        text=table_text,
                        section=f"Table {table_index}",
                        position=len(sections) + 1,
                    )
                )
    except Exception as exc:
        raise DocumentParseError(f"Could not parse DOCX: {path.name}") from exc
    return title, sections


def _parse_pptx(path: Path) -> tuple[str, Iterable[ParsedSection]]:
    try:
        from pptx import Presentation
    except ImportError as exc:  # pragma: no cover - installation failure
        raise DocumentParseError("PPTX parsing requires the 'documents' dependency extra") from exc
    try:
        presentation = Presentation(str(path))
        title = str(presentation.core_properties.title or path.stem)
        sections: list[ParsedSection] = []
        for position, slide in enumerate(presentation.slides, 1):
            texts = [
                paragraph.text.strip()
                for shape in slide.shapes
                if getattr(shape, "has_text_frame", False)
                for paragraph in shape.text_frame.paragraphs
                if paragraph.text.strip()
            ]
            for table_index, shape in enumerate(
                (shape for shape in slide.shapes if getattr(shape, "has_table", False)),
                1,
            ):
                rows = [
                    " | ".join(cell.text.strip() for cell in row.cells if cell.text.strip())
                    for row in shape.table.rows
                ]
                table_text = "\n".join(row for row in rows if row)
                if table_text:
                    texts.append(f"Table {table_index}:\n{table_text}")
            if getattr(slide, "has_notes_slide", False):
                notes_frame = getattr(slide.notes_slide, "notes_text_frame", None)
                notes = str(getattr(notes_frame, "text", "") or "").strip()
                if notes:
                    texts.append(f"Speaker notes:\n{notes}")
            if not texts:
                continue
            slide_title = ""
            if slide.shapes.title is not None:
                slide_title = slide.shapes.title.text.strip()
            sections.append(
                ParsedSection(
                    text="\n".join(texts),
                    section=slide_title or f"Slide {position}",
                    position=position,
                )
            )
    except Exception as exc:
        raise DocumentParseError(f"Could not parse PPTX: {path.name}") from exc
    return title, sections
