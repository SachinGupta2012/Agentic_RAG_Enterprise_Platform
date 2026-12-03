"""Launch the local-only document relevance review interface."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import cast

import uvicorn

from app.evaluation.document_review import (
    ReviewKind,
    build_targeted_review,
    correct_project_owner_provenance,
    create_review_app,
    finalize_targeted_review,
)

DEFAULT_ROOT = Path("data/semantic_evaluation/v1")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument(
        "--review",
        choices=("primary", "secondary", "targeted"),
        help="Choose one blinded worksheet. Run separate servers for separate reviewers.",
    )
    action.add_argument(
        "--prepare-targeted",
        action="store_true",
        help="Create the blinded worksheet for candidates listed in ambiguous_cases.json.",
    )
    action.add_argument(
        "--finalize-targeted",
        action="store_true",
        help="Validate the completed targeted worksheet and create comparison artifacts.",
    )
    action.add_argument(
        "--correct-project-owner-provenance",
        action="store_true",
        help="Record the confirmed full project-owner human review and refresh derived hashes.",
    )
    parser.add_argument("--root", type=Path, default=DEFAULT_ROOT)
    parser.add_argument("--port", type=int, default=8765)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if args.prepare_targeted:
        manifest = build_targeted_review(args.root)
        print(
            "Targeted review prepared: "
            f"{manifest['targeted_rows']} candidates across {manifest['unique_queries']} queries"
        )
        return 0
    if args.finalize_targeted:
        report = finalize_targeted_review(args.root)
        print(
            "Targeted review finalized: "
            f"{report['exact_agreements']} agreements, {report['disagreements']} disagreements"
        )
        return 0
    if args.correct_project_owner_provenance:
        correction = correct_project_owner_provenance(args.root)
        print(
            "Review provenance corrected: "
            f"{correction['primary_human_rows']} project-owner human rows, "
            f"{correction['targeted_human_rechecks']} targeted human rechecks"
        )
        return 0
    if not 1024 <= args.port <= 65535:
        raise ValueError("port must be between 1024 and 65535")
    review_kind = cast(ReviewKind, args.review)
    application = create_review_app(args.root, review_kind)
    url = f"http://127.0.0.1:{args.port}"
    print(f"Local {review_kind} relevance review: {url}")
    print("Press Ctrl+C to stop. The server is not exposed outside this computer.")
    uvicorn.run(application, host="127.0.0.1", port=args.port, log_level="warning")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
