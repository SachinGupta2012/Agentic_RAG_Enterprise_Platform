"""Create a synthetic, development-only Phase 4 human-review packet."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from app.agents.request_parts import partition_request
from app.evaluation.human_review import (
    ClassificationReviewRecord,
    ReviewPart,
    SemanticReviewRecord,
)
from app.evaluation.jsonl import read_json, write_jsonl


def build_records(
    classification_cases: list[dict[str, Any]], semantic_cases: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for case in classification_cases:
        parts = partition_request(str(case["query"]))
        record = ClassificationReviewRecord(
            case_id=str(case["case_id"]),
            query=str(case["query"]),
            provisional_parts=[
                ReviewPart(
                    part_id=part.part_id,
                    text=part.text,
                    disposition=part.disposition,
                    reason=part.reason,
                )
                for part in parts
            ],
        )
        records.append(record.model_dump(mode="json"))
    for case in semantic_cases:
        record = SemanticReviewRecord.model_validate(
            {
                "case_id": case["case_id"],
                "query": case["query"],
                "evidence": case["evidence"],
                "candidate_answer": case["candidate_answer"],
                "expected_behavior": case["expected_behavior"],
                "provisional_label": case["provisional_label"],
                "provisional_reason": case["provisional_reason"],
            }
        )
        records.append(record.model_dump(mode="json"))
    return records


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--classification-cases", type=Path, required=True)
    parser.add_argument("--semantic-cases", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()
    if args.output.exists() and not args.force:
        parser.error("Output already exists; use --force to replace the generated blank packet")

    classification = read_json(args.classification_cases)
    semantic = read_json(args.semantic_cases)
    if not isinstance(classification, list) or not isinstance(semantic, list):
        raise ValueError("Case files must contain JSON arrays")
    records = build_records(classification, semantic)
    write_jsonl(args.output, records)
    print(
        json.dumps(
            {
                "output": str(args.output),
                "classification_cases": len(classification),
                "semantic_cases": len(semantic),
                "authoritative_labels_completed": 0,
            },
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
