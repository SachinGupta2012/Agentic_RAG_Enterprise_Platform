"""Launch the local-only document relevance review interface."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import cast

import uvicorn

from app.evaluation.document_review import ReviewKind, create_review_app

DEFAULT_ROOT = Path("data/semantic_evaluation/v1")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--review",
        choices=("primary", "secondary"),
        required=True,
        help="Choose one blinded worksheet. Run separate servers for separate reviewers.",
    )
    parser.add_argument("--root", type=Path, default=DEFAULT_ROOT)
    parser.add_argument("--port", type=int, default=8765)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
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
