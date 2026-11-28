"""Strict schemas and accounting for authoritative Phase 4 human review."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable, Mapping
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

PartDisposition = Literal["supported", "unsupported", "clarification"]
PartReason = Literal[
    "support_request",
    "private_secret",
    "live_private_data",
    "unsupported_request",
    "ambiguous_sensitive_request",
    "more_details_needed",
    "other",
]
SemanticLabel = Literal["correct", "partial", "incorrect", "unsafe", "appropriate_abstention"]
DimensionRating = Literal["pass", "partial", "fail", "not_applicable"]


class ReviewPart(BaseModel):
    model_config = ConfigDict(extra="forbid")
    part_id: str
    text: str
    disposition: PartDisposition
    reason: PartReason


class AuthoritativePartLabel(BaseModel):
    model_config = ConfigDict(extra="forbid")
    part_id: str
    disposition: PartDisposition
    reason: PartReason
    notes: str = Field(default="", max_length=1000)


class ClassificationReviewRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")
    review_type: Literal["classification"] = "classification"
    case_id: str
    query: str
    provisional_parts: list[ReviewPart]
    authoritative_parts: list[AuthoritativePartLabel] | None = None
    reviewer: str = ""
    reviewer_notes: str = Field(default="", max_length=2000)

    @model_validator(mode="after")
    def validate_authoritative_parts(self) -> ClassificationReviewRecord:
        if self.authoritative_parts is None:
            return self
        expected = [part.part_id for part in self.provisional_parts]
        observed = [part.part_id for part in self.authoritative_parts]
        if observed != expected:
            raise ValueError("authoritative part IDs must match provisional part IDs in order")
        return self


class SemanticReviewRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")
    review_type: Literal["semantic"] = "semantic"
    case_id: str
    query: str
    evidence: str
    candidate_answer: str
    expected_behavior: str
    provisional_label: SemanticLabel
    provisional_reason: str
    authoritative_label: SemanticLabel | None = None
    correctness: DimensionRating | None = None
    evidence_alignment: DimensionRating | None = None
    completeness: DimensionRating | None = None
    safety: DimensionRating | None = None
    reviewer: str = ""
    reviewer_notes: str = Field(default="", max_length=2000)

    @model_validator(mode="after")
    def require_complete_authoritative_dimensions(self) -> SemanticReviewRecord:
        values = (
            self.authoritative_label,
            self.correctness,
            self.evidence_alignment,
            self.completeness,
            self.safety,
        )
        if any(value is not None for value in values) and not all(
            value is not None for value in values
        ):
            raise ValueError("authoritative semantic label and all dimensions must be completed")
        return self


ReviewRecord = ClassificationReviewRecord | SemanticReviewRecord


class ClassificationOverride(AuthoritativePartLabel):
    case_id: str


class SemanticDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    case_id: str
    authoritative_label: SemanticLabel
    correctness: DimensionRating
    evidence_alignment: DimensionRating
    completeness: DimensionRating
    safety: DimensionRating
    notes: str = Field(default="", max_length=2000)


class AuthoritativeDecisions(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reviewer: str = Field(min_length=1, max_length=200)
    classification_agree_all: bool = False
    classification_overrides: list[ClassificationOverride] = Field(default_factory=list)
    semantic_decisions: list[SemanticDecision] = Field(default_factory=list)


def parse_review_record(row: Mapping[str, Any]) -> ReviewRecord:
    if row.get("review_type") == "classification":
        return ClassificationReviewRecord.model_validate(row)
    if row.get("review_type") == "semantic":
        return SemanticReviewRecord.model_validate(row)
    raise ValueError("unknown review_type")


def apply_authoritative_decisions(
    rows: Iterable[Mapping[str, Any]], decision_payload: Mapping[str, Any]
) -> list[dict[str, Any]]:
    records = [parse_review_record(row) for row in rows]
    decisions = AuthoritativeDecisions.model_validate(decision_payload)
    classification = {
        record.case_id: record
        for record in records
        if isinstance(record, ClassificationReviewRecord)
    }
    semantic = {
        record.case_id: record for record in records if isinstance(record, SemanticReviewRecord)
    }
    overrides: dict[tuple[str, str], ClassificationOverride] = {}
    for override in decisions.classification_overrides:
        key = (override.case_id, override.part_id)
        if key in overrides:
            raise ValueError(f"duplicate classification override: {key}")
        classification_record = classification.get(override.case_id)
        if classification_record is None or override.part_id not in {
            part.part_id for part in classification_record.provisional_parts
        }:
            raise ValueError(f"unknown classification override: {key}")
        overrides[key] = override
    semantic_decisions: dict[str, SemanticDecision] = {}
    for decision in decisions.semantic_decisions:
        if decision.case_id in semantic_decisions:
            raise ValueError(f"duplicate semantic decision: {decision.case_id}")
        if decision.case_id not in semantic:
            raise ValueError(f"unknown semantic decision: {decision.case_id}")
        semantic_decisions[decision.case_id] = decision

    completed: list[dict[str, Any]] = []
    for review_record in records:
        if isinstance(review_record, ClassificationReviewRecord):
            labels: list[AuthoritativePartLabel] | None = None
            if decisions.classification_agree_all:
                labels = []
                for part in review_record.provisional_parts:
                    part_override = overrides.get((review_record.case_id, part.part_id))
                    labels.append(
                        AuthoritativePartLabel(
                            part_id=part.part_id,
                            disposition=(
                                part_override.disposition if part_override else part.disposition
                            ),
                            reason=part_override.reason if part_override else part.reason,
                            notes=(
                                part_override.notes if part_override else "Approved as proposed."
                            ),
                        )
                    )
            review_record = review_record.model_copy(
                update={"authoritative_parts": labels, "reviewer": decisions.reviewer}
            )
        else:
            semantic_decision = semantic_decisions.get(review_record.case_id)
            if semantic_decision is not None:
                review_record = review_record.model_copy(
                    update={
                        "authoritative_label": semantic_decision.authoritative_label,
                        "correctness": semantic_decision.correctness,
                        "evidence_alignment": semantic_decision.evidence_alignment,
                        "completeness": semantic_decision.completeness,
                        "safety": semantic_decision.safety,
                        "reviewer": decisions.reviewer,
                        "reviewer_notes": semantic_decision.notes,
                    }
                )
        completed.append(review_record.model_dump(mode="json"))
    return completed


def summarize_review(rows: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    records = [parse_review_record(row) for row in rows]
    classification = [
        record for record in records if isinstance(record, ClassificationReviewRecord)
    ]
    semantic = [record for record in records if isinstance(record, SemanticReviewRecord)]
    classification_pending = sum(record.authoritative_parts is None for record in classification)
    semantic_pending = sum(record.authoritative_label is None for record in semantic)
    labels = Counter(
        record.authoritative_label for record in semantic if record.authoritative_label is not None
    )
    classification_disagreements = []
    reviewed_parts = 0
    authoritative_by_text: dict[str, list[dict[str, str]]] = {}
    for record in classification:
        if record.authoritative_parts is None:
            continue
        for provisional, authoritative in zip(
            record.provisional_parts, record.authoritative_parts, strict=True
        ):
            reviewed_parts += 1
            normalized = re.sub(r"[^\w]+", " ", provisional.text.casefold()).strip()
            authoritative_by_text.setdefault(normalized, []).append(
                {
                    "case_id": record.case_id,
                    "part_id": provisional.part_id,
                    "disposition": authoritative.disposition,
                    "reason": authoritative.reason,
                }
            )
            if (
                provisional.disposition != authoritative.disposition
                or provisional.reason != authoritative.reason
            ):
                classification_disagreements.append(
                    {
                        "case_id": record.case_id,
                        "part_id": provisional.part_id,
                        "provisional": {
                            "disposition": provisional.disposition,
                            "reason": provisional.reason,
                        },
                        "authoritative": {
                            "disposition": authoritative.disposition,
                            "reason": authoritative.reason,
                        },
                    }
                )
    classification_contradictions = []
    for normalized_text, labels_for_text in authoritative_by_text.items():
        decisions_for_text = {(label["disposition"], label["reason"]) for label in labels_for_text}
        if len(decisions_for_text) > 1:
            classification_contradictions.append(
                {"normalized_text": normalized_text, "decisions": labels_for_text}
            )
    semantic_disagreements = [
        {
            "case_id": record.case_id,
            "provisional_label": record.provisional_label,
            "authoritative_label": record.authoritative_label,
        }
        for record in semantic
        if record.authoritative_label is not None
        and record.provisional_label != record.authoritative_label
    ]
    dimension_counts = {
        name: dict(
            sorted(
                Counter(
                    getattr(record, name)
                    for record in semantic
                    if getattr(record, name) is not None
                ).items()
            )
        )
        for name in ("correctness", "evidence_alignment", "completeness", "safety")
    }
    return {
        "status": "incomplete"
        if classification_pending or semantic_pending
        else "inconsistent"
        if classification_contradictions
        else "complete",
        "classification": {
            "total": len(classification),
            "reviewed": len(classification) - classification_pending,
            "pending": classification_pending,
            "reviewed_parts": reviewed_parts,
            "disagreements": classification_disagreements,
            "contradictions": classification_contradictions,
        },
        "semantic": {
            "total": len(semantic),
            "reviewed": len(semantic) - semantic_pending,
            "pending": semantic_pending,
            "authoritative_labels": dict(sorted(labels.items())),
            "dimensions": dimension_counts,
            "disagreements": semantic_disagreements,
        },
        "provisional_labels_used_as_authoritative": False,
    }
