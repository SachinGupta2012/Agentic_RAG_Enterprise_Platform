"""Opt-in process-restart check using synthetic history, never retrieval or generation."""

import argparse
import asyncio
import hashlib
import json
import subprocess
import sys
from uuid import UUID

from app.agents.state import OrchestrationResult
from app.core.config import get_settings
from app.main import create_app
from app.schemas.conversations import SubmitMessage


def digest(value: dict) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


async def phase(name: str, identity: str | None, run: str | None, expected: str | None) -> dict:
    if not get_settings().persistence_enabled:
        raise RuntimeError("Persistence must be explicitly enabled")
    application = create_app()
    async with application.router.lifespan_context(application):
        history = application.state.conversations
        if name == "create":
            conversation_id = UUID((await history.create())["id"])
            try:
                submission = SubmitMessage.model_validate(
                    {
                        "idempotency_key": "synthetic-process-restart",
                        "request": {"query": "Synthetic persistence verification, no retrieval."},
                    }
                )
                run_id, _, _ = await history.begin(conversation_id, submission)
                result = OrchestrationResult(
                    run_id=str(run_id),
                    outcome="needs_clarification",
                    reason="synthetic_check",
                    response=None,
                    qa_checks={},
                    knowledge_proposal=None,
                    events=[],
                    counters={},
                    total_latency_ms=0,
                    handoff_summary="Synthetic persistence check.",
                )
                payload = await history.finish(conversation_id, run_id, result, 200)
                return {
                    "conversation_id": str(conversation_id),
                    "run_id": str(run_id),
                    "digest": digest(payload),
                }
            except BaseException:
                await history.purge(conversation_id)
                raise
        if identity is None or run is None or expected is None:
            raise ValueError("Missing verification identifiers")
        conversation_id = UUID(identity)
        try:
            saved = await history.read_run(conversation_id, UUID(run))
            if saved["status"] != "completed" or digest(saved["result"]) != expected:
                raise RuntimeError("Persisted response mismatch")
            if len(await history.messages(conversation_id, 0, 50)) != 2:
                raise RuntimeError("Persisted message count mismatch")
        finally:
            await history.purge(conversation_id)
        return {"restart_verified": True, "synthetic_records_purged": True}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", required=True)
    parser.add_argument("--phase", choices=["create", "verify"])
    parser.add_argument("--conversation")
    parser.add_argument("--run")
    parser.add_argument("--digest")
    args = parser.parse_args()
    try:
        if args.phase:
            if sys.platform == "win32":
                asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
            print(
                json.dumps(asyncio.run(phase(args.phase, args.conversation, args.run, args.digest)))
            )
            return 0
        base = [sys.executable, "-m", "scripts.validate_persistence_live", "--live"]
        options = {"capture_output": True, "text": True, "check": True, "timeout": 120}
        created = subprocess.run([*base, "--phase", "create"], **options)
        identifiers = json.loads(created.stdout)
        verified = subprocess.run(
            [
                *base,
                "--phase",
                "verify",
                "--conversation",
                identifiers["conversation_id"],
                "--run",
                identifiers["run_id"],
                "--digest",
                identifiers["digest"],
            ],
            **options,
        )
        if not json.loads(verified.stdout)["restart_verified"]:
            raise RuntimeError("Restart verification failed")
        print(
            "Separate-process restart verified; synthetic conversation and related records purged."
        )
        return 0
    except Exception as exc:
        print(
            f"Persistence restart check failed ({type(exc).__name__}); no raw connection details shown."
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
