"""Validate and summarize a completed or in-progress Phase 4 review packet."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from app.evaluation.human_review import apply_authoritative_decisions, summarize_review
from app.evaluation.jsonl import read_json, read_jsonl


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--decisions", type=Path)
    args = parser.parse_args()
    rows = read_jsonl(args.input)
    if args.decisions:
        decisions = read_json(args.decisions)
        if not isinstance(decisions, dict):
            raise ValueError("Decision file must contain a JSON object")
        rows = apply_authoritative_decisions(rows, decisions)
    summary = summarize_review(rows)
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
