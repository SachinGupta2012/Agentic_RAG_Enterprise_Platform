"""Local-only browser interface for blinded document relevance review."""

from __future__ import annotations

import os
import threading
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, Response
from pydantic import BaseModel, Field, field_validator

from app.evaluation.jsonl import read_json, read_jsonl, sha256_file, write_json, write_jsonl

ReviewKind = Literal["primary", "secondary", "targeted"]

_REVIEW_FILES: dict[ReviewKind, str] = {
    "primary": "relevance_review_primary.jsonl",
    "secondary": "relevance_review_secondary.jsonl",
    "targeted": "relevance_review_targeted.jsonl",
}
_VISIBLE_FIELDS = (
    "review_id",
    "query_id",
    "query",
    "chunk_id",
    "source",
    "title",
    "section",
    "position",
    "snippet",
    "reviewer",
    "relevance",
    "reason",
)
_REQUIRED_FIELDS = frozenset(_VISIBLE_FIELDS) - {"reviewer", "relevance", "reason"}


class ReviewSubmission(BaseModel):
    """The only mutable fields in a relevance worksheet row."""

    reviewer: str = Field(min_length=1, max_length=200)
    relevance: Literal[0, 1, 2]
    reason: str = Field(default="", max_length=2000)

    @field_validator("reviewer", "reason")
    @classmethod
    def strip_text(cls, value: str) -> str:
        return value.strip()


class ReviewDataError(ValueError):
    """Raised when a worksheet does not satisfy the review contract."""


class ReviewerConflict(ValueError):
    """Raised when a worksheet would contain multiple reviewer identities."""


def build_targeted_review(root: Path) -> dict[str, Any]:
    """Create a label-blinded worksheet for candidates flagged as ambiguous."""

    resolved_root = root.resolve()
    if "tickets_eval.parquet" in resolved_root.as_posix().casefold():
        raise ReviewDataError("protected evaluation data is outside this workflow")
    source_path = resolved_root / "relevance_review_primary_reviewed.jsonl"
    ambiguous_path = resolved_root / "ambiguous_cases.json"
    evidence_path = resolved_root / "review_evidence.json"
    target_path = resolved_root / _REVIEW_FILES["targeted"]
    key_path = resolved_root / "relevance_review_targeted_key.jsonl"
    manifest_path = resolved_root / "targeted_review_manifest.json"
    inputs = (source_path, ambiguous_path, evidence_path)
    missing_inputs = [path.name for path in inputs if not path.is_file()]
    if missing_inputs:
        raise FileNotFoundError(f"targeted review inputs are missing: {', '.join(missing_inputs)}")
    outputs = (target_path, key_path, manifest_path)
    existing_outputs = [path.name for path in outputs if path.exists()]
    if existing_outputs:
        raise FileExistsError(
            f"targeted review artifacts already exist: {', '.join(existing_outputs)}"
        )

    source_rows = read_jsonl(source_path)
    source_by_id: dict[str, dict[str, Any]] = {}
    for row in source_rows:
        review_id = str(row.get("review_id") or "")
        if not review_id or review_id in source_by_id:
            raise ReviewDataError("reviewed primary worksheet has invalid or duplicate review IDs")
        source_by_id[review_id] = row
    ambiguous = read_json(ambiguous_path)
    if not isinstance(ambiguous, dict) or not isinstance(ambiguous.get("cases"), list):
        raise ReviewDataError("ambiguous_cases.json must contain a cases array")
    selected_ids = {
        str(review_id)
        for case in ambiguous["cases"]
        if isinstance(case, dict)
        for review_id in case.get("candidate_review_ids", [])
        if str(review_id).strip()
    }
    if not selected_ids:
        raise ReviewDataError("ambiguous cases do not identify any review candidates")
    unknown_ids = sorted(selected_ids - source_by_id.keys())
    if unknown_ids:
        sample = ", ".join(unknown_ids[:5])
        raise ReviewDataError(f"ambiguous cases reference unknown review IDs: {sample}")

    evidence = read_json(evidence_path)
    if not isinstance(evidence, dict) or not isinstance(evidence.get("reviews"), list):
        raise ReviewDataError("review_evidence.json must contain a reviews array")
    evidence_by_id = {
        str(row.get("review_id")): row
        for row in evidence["reviews"]
        if isinstance(row, dict) and row.get("review_id")
    }
    missing_evidence = sorted(selected_ids - evidence_by_id.keys())
    if missing_evidence:
        sample = ", ".join(missing_evidence[:5])
        raise ReviewDataError(f"targeted candidates are missing evidence records: {sample}")

    targeted_rows: list[dict[str, Any]] = []
    comparison_rows: list[dict[str, Any]] = []
    for source_row in source_rows:
        review_id = str(source_row["review_id"])
        if review_id not in selected_ids:
            continue
        targeted_rows.append(
            {
                **source_row,
                "reviewer": "",
                "relevance": None,
                "reason": "",
            }
        )
        comparison_rows.append(
            {
                "review_id": review_id,
                "query_id": source_row["query_id"],
                "chunk_id": source_row["chunk_id"],
                "prior_reviewer": source_row.get("reviewer", ""),
                "prior_relevance": source_row.get("relevance"),
                "prior_reason": source_row.get("reason", ""),
                "prior_origin": evidence_by_id[review_id].get("review_origin", "unknown"),
            }
        )
    if len(targeted_rows) != len(selected_ids):
        raise ReviewDataError("targeted worksheet does not cover every selected candidate")

    _atomic_write_jsonl(target_path, targeted_rows)
    _atomic_write_jsonl(key_path, comparison_rows)
    manifest: dict[str, Any] = {
        "manifest_version": "targeted-document-review-v1",
        "created_at": datetime.now(UTC).isoformat(),
        "source_reviewed_sha256": sha256_file(source_path),
        "ambiguous_cases_sha256": sha256_file(ambiguous_path),
        "review_evidence_sha256": sha256_file(evidence_path),
        "targeted_review_sha256": sha256_file(target_path),
        "comparison_key_sha256": sha256_file(key_path),
        "targeted_rows": len(targeted_rows),
        "unique_queries": len({str(row["query_id"]) for row in targeted_rows}),
        "blinded_fields": ["reviewer", "relevance", "reason"],
    }
    _atomic_write_json(manifest_path, manifest)
    return manifest


def finalize_targeted_review(root: Path) -> dict[str, Any]:
    """Validate a completed targeted audit and create a provenance-correct primary candidate."""

    resolved_root = root.resolve()
    if "tickets_eval.parquet" in resolved_root.as_posix().casefold():
        raise ReviewDataError("protected evaluation data is outside this workflow")
    source_path = resolved_root / "relevance_review_primary_reviewed.jsonl"
    targeted_path = resolved_root / _REVIEW_FILES["targeted"]
    key_path = resolved_root / "relevance_review_targeted_key.jsonl"
    evidence_path = resolved_root / "review_evidence.json"
    ambiguous_path = resolved_root / "ambiguous_cases.json"
    manifest_path = resolved_root / "targeted_review_manifest.json"
    validated_path = resolved_root / "relevance_review_primary_validated.jsonl"
    report_path = resolved_root / "targeted_review_comparison.json"
    required = (
        source_path,
        targeted_path,
        key_path,
        evidence_path,
        ambiguous_path,
        manifest_path,
    )
    missing = [path.name for path in required if not path.is_file()]
    if missing:
        raise FileNotFoundError(f"targeted finalization inputs are missing: {', '.join(missing)}")
    outputs = (validated_path, report_path)
    existing = [path.name for path in outputs if path.exists()]
    if existing:
        raise FileExistsError(
            f"targeted finalization artifacts already exist: {', '.join(existing)}"
        )

    manifest = read_json(manifest_path)
    if not isinstance(manifest, dict) or manifest.get("manifest_version") != (
        "targeted-document-review-v1"
    ):
        raise ReviewDataError("targeted review manifest is invalid")
    expected_hashes = {
        source_path: manifest.get("source_reviewed_sha256"),
        ambiguous_path: manifest.get("ambiguous_cases_sha256"),
        evidence_path: manifest.get("review_evidence_sha256"),
        key_path: manifest.get("comparison_key_sha256"),
    }
    changed_inputs = [
        path.name for path, digest in expected_hashes.items() if sha256_file(path) != digest
    ]
    if changed_inputs:
        raise ReviewDataError(f"targeted review inputs changed: {', '.join(changed_inputs)}")

    source_rows = read_jsonl(source_path)
    targeted_rows = read_jsonl(targeted_path)
    key_rows = read_jsonl(key_path)
    if len(targeted_rows) != int(manifest.get("targeted_rows", 0)):
        raise ReviewDataError("completed targeted worksheet row count changed")
    source_by_id = _unique_rows_by_id(source_rows, "reviewed primary worksheet")
    targeted_by_id = _unique_rows_by_id(targeted_rows, "targeted worksheet")
    key_by_id = _unique_rows_by_id(key_rows, "targeted comparison key")
    if targeted_by_id.keys() != key_by_id.keys():
        raise ReviewDataError("targeted worksheet and comparison key do not cover the same IDs")

    mutable_fields = {"reviewer", "relevance", "reason"}
    reviewers: set[str] = set()
    for review_id, row in targeted_by_id.items():
        source_row = source_by_id.get(review_id)
        if source_row is None:
            raise ReviewDataError(f"targeted worksheet contains unknown review ID: {review_id}")
        if row.keys() != source_row.keys():
            raise ReviewDataError(f"targeted worksheet fields changed for {review_id}")
        for field in row.keys() - mutable_fields:
            if row[field] != source_row[field]:
                raise ReviewDataError(f"targeted immutable field changed: {review_id}.{field}")
        try:
            submission = ReviewSubmission.model_validate(
                {
                    "reviewer": row.get("reviewer"),
                    "relevance": row.get("relevance"),
                    "reason": row.get("reason", ""),
                }
            )
        except ValueError as exc:
            raise ReviewDataError(f"targeted review is incomplete for {review_id}") from exc
        reviewers.add(submission.reviewer)
    if len(reviewers) != 1:
        raise ReviewDataError("targeted worksheet must contain exactly one reviewer identity")

    evidence = read_json(evidence_path)
    if not isinstance(evidence, dict) or not isinstance(evidence.get("reviews"), list):
        raise ReviewDataError("review_evidence.json must contain a reviews array")
    evidence_by_id = {
        str(row.get("review_id")): row
        for row in evidence["reviews"]
        if isinstance(row, dict) and row.get("review_id")
    }
    if source_by_id.keys() - evidence_by_id.keys():
        raise ReviewDataError("review evidence does not cover the full primary worksheet")

    prior_labels: list[int] = []
    human_labels: list[int] = []
    disagreements: list[dict[str, Any]] = []
    confusion = {str(prior): {str(human): 0 for human in range(3)} for prior in range(3)}
    for review_id, row in targeted_by_id.items():
        key = key_by_id[review_id]
        prior = key.get("prior_relevance")
        human = row.get("relevance")
        if prior not in (0, 1, 2) or human not in (0, 1, 2):
            raise ReviewDataError(f"comparison labels are invalid for {review_id}")
        prior_label = int(prior)
        human_label = int(human)
        prior_labels.append(prior_label)
        human_labels.append(human_label)
        confusion[str(prior_label)][str(human_label)] += 1
        if prior_label != human_label:
            disagreements.append(
                {
                    "review_id": review_id,
                    "query_id": row["query_id"],
                    "chunk_id": row["chunk_id"],
                    "prior_relevance": prior_label,
                    "human_relevance": human_label,
                    "prior_reason": key.get("prior_reason", ""),
                    "human_reason": row.get("reason", ""),
                    "human_reviewer": row["reviewer"],
                    "prior_origin": key.get("prior_origin", "unknown"),
                }
            )

    validated_rows: list[dict[str, Any]] = []
    provenance_counts: dict[str, int] = {}
    for source_row in source_rows:
        review_id = str(source_row["review_id"])
        if review_id in targeted_by_id:
            targeted = targeted_by_id[review_id]
            validated = {
                **source_row,
                "reviewer": targeted["reviewer"],
                "relevance": targeted["relevance"],
                "reason": targeted.get("reason", ""),
            }
            provenance = "project_owner_human_review_rechecked"
        else:
            validated = dict(source_row)
            provenance = "project_owner_human_review"
        validated_rows.append(validated)
        provenance_counts[provenance] = provenance_counts.get(provenance, 0) + 1

    _atomic_write_jsonl(validated_path, validated_rows)
    exact_agreements = len(targeted_rows) - len(disagreements)
    prior_has_variance = len(set(prior_labels)) > 1
    human_has_variance = len(set(human_labels)) > 1
    report: dict[str, Any] = {
        "report_version": "targeted-document-review-comparison-v1",
        "created_at": datetime.now(UTC).isoformat(),
        "reviewer": next(iter(reviewers)),
        "rows": len(targeted_rows),
        "unique_queries": len({str(row["query_id"]) for row in targeted_rows}),
        "exact_agreements": exact_agreements,
        "disagreements": len(disagreements),
        "exact_agreement_rate": round(exact_agreements / len(targeted_rows), 4),
        "weighted_cohen_kappa": None,
        "kappa_interpretation": (
            "not_identifiable_prior_single_class"
            if not prior_has_variance
            else "not_identifiable_human_single_class"
            if not human_has_variance
            else "not_computed_for_targeted_nonrandom_sample"
        ),
        "prior_label_distribution": _label_distribution(prior_labels),
        "human_label_distribution": _label_distribution(human_labels),
        "confusion_matrix_prior_by_human": confusion,
        "disagreement_rows": disagreements,
        "provenance_counts": provenance_counts,
        "primary_review_provenance": {"project_owner_human_review": len(source_rows)},
        "verification_counts": {"targeted_human_recheck": len(targeted_rows)},
        "source_reviewed_sha256": sha256_file(source_path),
        "completed_targeted_sha256": sha256_file(targeted_path),
        "comparison_key_sha256": sha256_file(key_path),
        "validated_primary_sha256": sha256_file(validated_path),
        "protected_evaluation_data_read": False,
    }
    _atomic_write_json(report_path, report)
    return report


def correct_project_owner_provenance(root: Path) -> dict[str, Any]:
    """Record confirmed full project-owner human review and refresh derived artifacts."""

    resolved_root = root.resolve()
    source_path = resolved_root / "relevance_review_primary_reviewed.jsonl"
    evidence_path = resolved_root / "review_evidence.json"
    ambiguous_path = resolved_root / "ambiguous_cases.json"
    targeted_path = resolved_root / _REVIEW_FILES["targeted"]
    key_path = resolved_root / "relevance_review_targeted_key.jsonl"
    manifest_path = resolved_root / "targeted_review_manifest.json"
    validated_path = resolved_root / "relevance_review_primary_validated.jsonl"
    report_path = resolved_root / "targeted_review_comparison.json"
    required = (
        source_path,
        evidence_path,
        ambiguous_path,
        targeted_path,
        key_path,
        manifest_path,
        validated_path,
        report_path,
    )
    missing = [path.name for path in required if not path.is_file()]
    if missing:
        raise FileNotFoundError(f"provenance correction inputs are missing: {', '.join(missing)}")

    source_rows = read_jsonl(source_path)
    source_by_id = _unique_rows_by_id(source_rows, "reviewed primary worksheet")
    reviewers = {
        str(row.get("reviewer") or "").strip()
        for row in source_rows
        if str(row.get("reviewer") or "").strip()
    }
    if len(reviewers) != 1 or any(row.get("relevance") not in (0, 1, 2) for row in source_rows):
        raise ReviewDataError(
            "full project-owner review must have one reviewer and complete labels"
        )
    reviewer = next(iter(reviewers))

    evidence = read_json(evidence_path)
    if not isinstance(evidence, dict) or not isinstance(evidence.get("reviews"), list):
        raise ReviewDataError("review_evidence.json must contain a reviews array")
    evidence_ids = {
        str(row.get("review_id"))
        for row in evidence["reviews"]
        if isinstance(row, dict) and row.get("review_id")
    }
    if evidence_ids != source_by_id.keys():
        raise ReviewDataError("review evidence must cover exactly the full primary worksheet")
    evidence["method"] = (
        "Project-owner candidate-level human review against local original source files. "
        "Semantic relevance is graded against the visible snippet, with source locators and "
        "supporting evidence retained for verification."
    )
    evidence["reviewer_attribution"] = (
        f"All {len(source_rows)} primary rows were personally reviewed by {reviewer}. "
        "The targeted worksheet is a separate human recheck of flagged candidates."
    )
    for row in evidence["reviews"]:
        if isinstance(row, dict):
            row["review_origin"] = "project_owner_human_review"
    _atomic_write_json(evidence_path, evidence)

    ambiguous = read_json(ambiguous_path)
    if not isinstance(ambiguous, dict):
        raise ReviewDataError("ambiguous_cases.json must be a JSON object")
    ambiguous["methodology_note"] = (
        "Flags for targeted human recheck and corpus/retrieval improvement, not changes to the "
        "original expected_answerability field. The full primary worksheet was personally "
        "reviewed by the project owner."
    )
    _atomic_write_json(ambiguous_path, ambiguous)

    key_rows = read_jsonl(key_path)
    for row in key_rows:
        row["prior_origin"] = "project_owner_human_review"
    _atomic_write_jsonl(key_path, key_rows)

    manifest = read_json(manifest_path)
    if not isinstance(manifest, dict):
        raise ReviewDataError("targeted review manifest must be a JSON object")
    manifest["source_reviewed_sha256"] = sha256_file(source_path)
    manifest["review_evidence_sha256"] = sha256_file(evidence_path)
    manifest["ambiguous_cases_sha256"] = sha256_file(ambiguous_path)
    manifest["comparison_key_sha256"] = sha256_file(key_path)
    manifest["provenance"] = "project_owner_human_review_with_targeted_human_recheck"
    _atomic_write_json(manifest_path, manifest)

    targeted_rows = read_jsonl(targeted_path)
    targeted_by_id = _unique_rows_by_id(targeted_rows, "targeted worksheet")
    validated_rows: list[dict[str, Any]] = []
    for source_row in source_rows:
        targeted = targeted_by_id.get(str(source_row["review_id"]))
        if targeted is None:
            validated_rows.append(dict(source_row))
        else:
            validated_rows.append(
                {
                    **source_row,
                    "reviewer": targeted["reviewer"],
                    "relevance": targeted["relevance"],
                    "reason": targeted.get("reason", ""),
                }
            )
    _atomic_write_jsonl(validated_path, validated_rows)

    report = read_json(report_path)
    if not isinstance(report, dict):
        raise ReviewDataError("targeted comparison report must be a JSON object")
    for row in report.get("disagreement_rows", []):
        if isinstance(row, dict):
            row["prior_origin"] = "project_owner_human_review"
    rechecked = len(targeted_rows)
    report["provenance_counts"] = {
        "project_owner_human_review": len(source_rows) - rechecked,
        "project_owner_human_review_rechecked": rechecked,
    }
    report["primary_review_provenance"] = {"project_owner_human_review": len(source_rows)}
    report["verification_counts"] = {"targeted_human_recheck": rechecked}
    report["provenance_note"] = (
        "All primary labels were personally reviewed by the project owner; the targeted audit "
        "is a second human pass over flagged candidates."
    )
    report["source_reviewed_sha256"] = sha256_file(source_path)
    report["comparison_key_sha256"] = sha256_file(key_path)
    report["validated_primary_sha256"] = sha256_file(validated_path)
    _atomic_write_json(report_path, report)
    return {
        "reviewer": reviewer,
        "primary_human_rows": len(source_rows),
        "targeted_human_rechecks": rechecked,
        "validated_primary_sha256": report["validated_primary_sha256"],
    }


def _unique_rows_by_id(rows: list[dict[str, Any]], description: str) -> dict[str, dict[str, Any]]:
    indexed: dict[str, dict[str, Any]] = {}
    for row in rows:
        review_id = str(row.get("review_id") or "")
        if not review_id or review_id in indexed:
            raise ReviewDataError(f"{description} has invalid or duplicate review IDs")
        indexed[review_id] = row
    return indexed


def _label_distribution(labels: list[int]) -> dict[str, int]:
    return {str(grade): labels.count(grade) for grade in range(3)}


class ReviewStore:
    """Read and atomically update one fixed blinded review worksheet."""

    def __init__(self, root: Path, review_kind: ReviewKind) -> None:
        resolved_root = root.resolve()
        if "tickets_eval.parquet" in resolved_root.as_posix().casefold():
            raise ReviewDataError("protected evaluation data is outside this workflow")
        self.review_kind = review_kind
        self.path = resolved_root / _REVIEW_FILES[review_kind]
        if not self.path.is_file():
            raise FileNotFoundError(f"review worksheet not found: {self.path}")
        self._lock = threading.RLock()
        self._load_rows()

    def _load_rows(self) -> list[dict[str, Any]]:
        rows = read_jsonl(self.path)
        if not rows:
            raise ReviewDataError("review worksheet is empty")
        seen: set[str] = set()
        for index, row in enumerate(rows, start=1):
            missing = _REQUIRED_FIELDS - row.keys()
            if missing:
                names = ", ".join(sorted(missing))
                raise ReviewDataError(f"{self.path.name}:{index}: missing fields: {names}")
            review_id = str(row["review_id"])
            if not review_id or review_id in seen:
                raise ReviewDataError(f"{self.path.name}:{index}: invalid or duplicate review_id")
            seen.add(review_id)
            relevance = row.get("relevance")
            if relevance is not None and relevance not in (0, 1, 2):
                raise ReviewDataError(f"{self.path.name}:{index}: relevance must be 0, 1 or 2")
            reviewer = row.get("reviewer", "")
            if not isinstance(reviewer, str):
                raise ReviewDataError(f"{self.path.name}:{index}: reviewer must be text")
        return rows

    @staticmethod
    def _is_complete(row: dict[str, Any]) -> bool:
        return row.get("relevance") in (0, 1, 2) and bool(str(row.get("reviewer") or "").strip())

    def state(self, index: int | None = None) -> dict[str, Any]:
        """Return progress and one display-safe worksheet row."""

        with self._lock:
            rows = self._load_rows()
            total = len(rows)
            incomplete = [
                position for position, row in enumerate(rows) if not self._is_complete(row)
            ]
            selected = incomplete[0] if index is None and incomplete else (index or 0)
            if selected < 0 or selected >= total:
                raise IndexError("review index is outside the worksheet")
            row = rows[selected]
            visible = {field: row.get(field) for field in _VISIBLE_FIELDS}
            return {
                "review_kind": self.review_kind,
                "index": selected,
                "total": total,
                "completed": total - len(incomplete),
                "is_complete": not incomplete,
                "first_incomplete_index": incomplete[0] if incomplete else None,
                "row": visible,
            }

    def save(self, review_id: str, submission: ReviewSubmission) -> dict[str, Any]:
        """Update mutable fields and atomically replace the worksheet."""

        with self._lock:
            rows = self._load_rows()
            reviewers = {
                str(row.get("reviewer") or "").strip() for row in rows if self._is_complete(row)
            }
            reviewers.discard("")
            if reviewers and submission.reviewer not in reviewers:
                existing = ", ".join(sorted(reviewers))
                raise ReviewerConflict(
                    f"this worksheet belongs to reviewer {existing}; use the same identity"
                )
            selected: int | None = None
            for index, row in enumerate(rows):
                if str(row["review_id"]) == review_id:
                    selected = index
                    row["reviewer"] = submission.reviewer
                    row["relevance"] = submission.relevance
                    row["reason"] = submission.reason
                    break
            if selected is None:
                raise KeyError(review_id)
            self._atomic_write(rows)
            return self.state(selected)

    def _atomic_write(self, rows: list[dict[str, Any]]) -> None:
        _atomic_write_jsonl(self.path, rows)


def _atomic_write_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        write_jsonl(temporary, rows)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        write_json(temporary, payload)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def create_review_app(root: Path, review_kind: ReviewKind) -> FastAPI:
    """Create the local-only FastAPI reviewer for one worksheet."""

    store = ReviewStore(root, review_kind)
    application = FastAPI(
        title="Document relevance review",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )

    @application.middleware("http")
    async def security_headers(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = (
            "default-src 'none'; connect-src 'self'; "
            "style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
            "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
        )
        return response

    @application.get("/", response_class=HTMLResponse)
    def index() -> HTMLResponse:
        return HTMLResponse(_REVIEW_HTML)

    @application.get("/api/state")
    def get_state(index: int | None = Query(default=None, ge=0)) -> dict[str, Any]:
        try:
            return store.state(index)
        except IndexError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @application.post("/api/reviews/{review_id}")
    def save_review(review_id: str, submission: ReviewSubmission) -> dict[str, Any]:
        try:
            return store.save(review_id, submission)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="review row not found") from exc
        except ReviewerConflict as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    return application


_REVIEW_HTML = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Document relevance review</title>
  <style>
    :root { color-scheme: light; font-family: Inter, ui-sans-serif, system-ui, sans-serif; }
    * { box-sizing: border-box; }
    body { margin: 0; background: #eef2f7; color: #172033; font-size: 16px; }
    main { width: min(1060px, calc(100% - 32px)); margin: 24px auto 48px; }
    header, .card { background: #fff; border: 1px solid #d8e0eb; border-radius: 14px; }
    header { padding: 20px 24px; margin-bottom: 16px; }
    h1 { margin: 0 0 8px; font-size: 1.55rem; }
    .subtle { color: #5b667a; }
    .progress-row { display: flex; gap: 16px; align-items: center; margin-top: 16px; }
    progress { width: 100%; height: 14px; accent-color: #2457d6; }
    .card { padding: 22px 24px; margin-top: 16px; }
    .eyebrow { color: #2457d6; font-weight: 700; font-size: .9rem; letter-spacing: .03em; }
    .query { font-size: 1.25rem; line-height: 1.45; margin: 8px 0 18px; }
    .meta { display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 14px; }
    .chip { background: #e9eef8; border-radius: 999px; padding: 6px 10px; color: #38445a; font-size: .9rem; }
    .snippet { white-space: pre-wrap; line-height: 1.65; border-left: 4px solid #9db3e8; padding: 14px 16px; background: #f7f9fc; border-radius: 6px; }
    label { display: block; font-weight: 650; margin-bottom: 7px; }
    input, textarea { width: 100%; border: 1px solid #b8c3d3; border-radius: 8px; padding: 11px 12px; font: inherit; }
    input:focus, textarea:focus, button:focus-visible { outline: 3px solid #9db9ff; outline-offset: 2px; }
    textarea { min-height: 84px; resize: vertical; }
    .field { margin-bottom: 18px; }
    .ratings { display: grid; grid-template-columns: repeat(3, 1fr); gap: 10px; margin: 8px 0 20px; }
    button { border: 1px solid #aeb9c9; border-radius: 9px; padding: 11px 14px; background: #fff; color: #172033; font: inherit; font-weight: 650; cursor: pointer; }
    button:hover { background: #f0f4fa; }
    button.selected { border-color: #2457d6; background: #e6edff; color: #173b9c; }
    button.primary { border-color: #2457d6; background: #2457d6; color: white; }
    button.primary:hover { background: #1d46ae; }
    button:disabled { opacity: .5; cursor: not-allowed; }
    .actions { display: flex; flex-wrap: wrap; gap: 10px; justify-content: space-between; }
    .actions > div { display: flex; gap: 10px; }
    #status { min-height: 24px; margin-top: 12px; color: #31523a; }
    #status.error { color: #a32121; }
    .complete { text-align: center; padding: 36px 24px; }
    kbd { background: #e9eef8; border: 1px solid #cbd4e2; border-radius: 4px; padding: 1px 5px; }
    @media (max-width: 660px) {
      main { width: min(100% - 20px, 1060px); margin-top: 10px; }
      header, .card { padding: 18px; }
      .ratings { grid-template-columns: 1fr; }
      .actions { display: grid; }
      .actions > div { display: grid; grid-template-columns: 1fr 1fr; }
    }
  </style>
</head>
<body>
<main>
  <header>
    <h1>Document relevance review</h1>
    <div class="subtle"><span id="kind">Loading</span> worksheet · scores and variants are hidden</div>
    <div class="progress-row">
      <progress id="progress" max="1" value="0"></progress>
      <strong id="progressText">0 / 0</strong>
    </div>
  </header>

  <section id="reviewArea">
    <article class="card">
      <div class="eyebrow" id="queryId"></div>
      <div class="query" id="query"></div>
      <div class="meta">
        <span class="chip" id="source"></span>
        <span class="chip" id="title"></span>
        <span class="chip" id="section"></span>
      </div>
      <div class="snippet" id="snippet"></div>
    </article>

    <section class="card" aria-labelledby="judgmentHeading">
      <h2 id="judgmentHeading">Your judgment</h2>
      <div class="field">
        <label for="reviewer">Reviewer identifier</label>
        <input id="reviewer" maxlength="200" autocomplete="off" placeholder="For example: project-owner">
      </div>
      <label>Relevance</label>
      <div class="ratings" role="group" aria-label="Relevance score">
        <button type="button" data-score="0"><kbd>0</kbd> Irrelevant</button>
        <button type="button" data-score="1"><kbd>1</kbd> Partially relevant</button>
        <button type="button" data-score="2"><kbd>2</kbd> Strongly relevant</button>
      </div>
      <div class="field">
        <label for="reason">Reason <span class="subtle">(optional)</span></label>
        <textarea id="reason" maxlength="2000" placeholder="Short explanation when useful"></textarea>
      </div>
      <div class="actions">
        <div>
          <button type="button" id="previous">Previous</button>
          <button type="button" id="next">Next</button>
        </div>
        <div>
          <button type="button" id="resume">First unfinished</button>
          <button type="button" class="primary" id="save">Save &amp; next</button>
        </div>
      </div>
      <div id="status" role="status" aria-live="polite"></div>
    </section>
  </section>

  <section id="completeArea" class="card complete" hidden>
    <h2>Worksheet complete</h2>
    <p>All judgments are saved. You can close this window and run the scoring step.</p>
    <button type="button" id="reviewPrevious">Review previous item</button>
  </section>
</main>
<script>
  const ui = {
    kind: document.querySelector('#kind'), progress: document.querySelector('#progress'),
    progressText: document.querySelector('#progressText'), queryId: document.querySelector('#queryId'),
    query: document.querySelector('#query'), source: document.querySelector('#source'),
    title: document.querySelector('#title'), section: document.querySelector('#section'),
    snippet: document.querySelector('#snippet'), reviewer: document.querySelector('#reviewer'),
    reason: document.querySelector('#reason'), previous: document.querySelector('#previous'),
    next: document.querySelector('#next'), resume: document.querySelector('#resume'),
    save: document.querySelector('#save'), status: document.querySelector('#status'),
    reviewArea: document.querySelector('#reviewArea'), completeArea: document.querySelector('#completeArea'),
    reviewPrevious: document.querySelector('#reviewPrevious'), ratings: [...document.querySelectorAll('[data-score]')]
  };
  let state = null;
  let selectedScore = null;

  function message(text, isError = false) {
    ui.status.textContent = text;
    ui.status.classList.toggle('error', isError);
  }

  function selectScore(score) {
    selectedScore = score === null || score === undefined || score === '' ? null : Number(score);
    ui.ratings.forEach(button => button.classList.toggle('selected', Number(button.dataset.score) === selectedScore));
  }

  async function load(index = null, forceReview = false) {
    const suffix = index === null ? '' : `?index=${index}`;
    const response = await fetch(`/api/state${suffix}`);
    if (!response.ok) throw new Error((await response.json()).detail || 'Unable to load review');
    render(await response.json(), forceReview);
  }

  function render(nextState, forceReview = false) {
    state = nextState;
    const row = state.row;
    ui.kind.textContent = state.review_kind === 'primary'
      ? 'Primary reviewer'
      : state.review_kind === 'secondary'
        ? 'Independent secondary reviewer'
        : 'Targeted human audit';
    ui.progress.max = state.total;
    ui.progress.value = state.completed;
    ui.progressText.textContent = `${state.completed} / ${state.total}`;
    ui.queryId.textContent = `${row.query_id} · Item ${state.index + 1} of ${state.total}`;
    ui.query.textContent = row.query || '';
    ui.source.textContent = `Source: ${row.source || 'Unknown'}`;
    ui.title.textContent = `Title: ${row.title || 'Untitled'}`;
    ui.section.textContent = `Section: ${row.section || 'Not specified'}`;
    ui.snippet.textContent = row.snippet || '';
    const reviewerKey = `document-reviewer-${state.review_kind}`;
    ui.reviewer.value = row.reviewer || localStorage.getItem(reviewerKey) || '';
    ui.reason.value = row.reason || '';
    selectScore(row.relevance);
    ui.previous.disabled = state.index === 0;
    ui.next.disabled = state.index >= state.total - 1;
    const showCompletion = state.is_complete && !forceReview;
    ui.reviewArea.hidden = showCompletion;
    ui.completeArea.hidden = !showCompletion;
    message('');
  }

  async function save() {
    const reviewer = ui.reviewer.value.trim();
    if (!reviewer) return message('Enter a reviewer identifier before saving.', true);
    if (![0, 1, 2].includes(selectedScore)) return message('Choose relevance 0, 1, or 2.', true);
    ui.save.disabled = true;
    try {
      localStorage.setItem(`document-reviewer-${state.review_kind}`, reviewer);
      const response = await fetch(`/api/reviews/${encodeURIComponent(state.row.review_id)}`, {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({reviewer, relevance: selectedScore, reason: ui.reason.value.trim()})
      });
      if (!response.ok) throw new Error((await response.json()).detail || 'Unable to save review');
      const savedIndex = state.index;
      const nextIndex = Math.min(savedIndex + 1, state.total - 1);
      await load(nextIndex);
      message('Saved.');
    } catch (error) {
      message(error.message, true);
    } finally {
      ui.save.disabled = false;
    }
  }

  ui.ratings.forEach(button => button.addEventListener('click', () => selectScore(button.dataset.score)));
  ui.previous.addEventListener('click', () => load(state.index - 1).catch(error => message(error.message, true)));
  ui.next.addEventListener('click', () => load(state.index + 1).catch(error => message(error.message, true)));
  ui.resume.addEventListener('click', () => load(state.first_incomplete_index).catch(error => message(error.message, true)));
  ui.save.addEventListener('click', save);
  ui.reviewPrevious.addEventListener('click', () => {
    ui.reviewArea.hidden = false; ui.completeArea.hidden = true;
    load(state.total - 1, true).catch(error => message(error.message, true));
  });
  document.addEventListener('keydown', event => {
    if (event.target.matches('input, textarea')) return;
    if (['0', '1', '2'].includes(event.key)) selectScore(event.key);
    if (event.key === 'Enter') save();
  });
  load().catch(error => message(error.message, true));
</script>
</body>
</html>
"""
