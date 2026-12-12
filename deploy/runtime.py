"""Entrypoints for the API image and private worker image on AWS Lambda."""

import asyncio
import hashlib
import hmac
import json
import logging
import os
import re
from functools import lru_cache
from uuid import UUID

from fastapi import HTTPException
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy.exc import SQLAlchemyError
from starlette.datastructures import Headers
from starlette.responses import JSONResponse


@lru_cache
def configure():
    import boto3

    raw = boto3.client("ssm").get_parameter(
        Name=os.environ["CONFIG_PARAMETER"], WithDecryption=True
    )
    values = json.loads(raw["Parameter"]["Value"])
    required = {
        "DATABASE_URL",
        "QDRANT_URL",
        "QDRANT_API_KEY",
        "GROQ_API_KEY",
        "JINA_API_KEY",
        "OWNER_TOKEN_SHA256",
    }
    optional = {
        "VALKEY_URL",
        "QDRANT_COLLECTION",
        "DOCUMENT_COLLECTION",
        "GENERATION_GROQ_MODEL",
        "QDRANT_DENSE_MODEL",
        "QDRANT_SPARSE_MODEL",
        "DATABASE_SCHEMA",
    }
    if not isinstance(values, dict) or not all(
        isinstance(values.get(k), str) and values[k] for k in required
    ):
        raise RuntimeError("Missing deployment configuration")
    digest = values["OWNER_TOKEN_SHA256"]
    if len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
        raise RuntimeError("Invalid owner token digest")
    for key in (required | optional) - {"OWNER_TOKEN_SHA256"}:
        if key in values:
            os.environ[key] = values[key]
    return digest


class WorkspaceAccess:
    def __init__(self, app, digest, application):
        self.app = app
        self.digest = digest
        self.application = application

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and (scope["path"], scope["method"]) != ("/health", "GET"):
            headers = Headers(scope=scope).getlist("authorization")
            token = (
                headers[0].removeprefix("Bearer ")
                if len(headers) == 1 and headers[0].startswith("Bearer ")
                else ""
            )
            if re.fullmatch(r"guest\.[0-9a-f]{64}", token):
                prefix = "/api/v1/"
                path = scope["path"].removeprefix(prefix)
                method = scope["method"]
                if path == "conversations" or path.startswith("conversations/"):
                    category = "workspace"
                elif (method, path) in {
                    ("GET", "documents/health"),
                    ("POST", "documents/search"),
                    ("GET", "retrieval/health"),
                    ("POST", "retrieval/search"),
                }:
                    category = "search"
                else:
                    await JSONResponse(
                        {"detail": "Unavailable in the guest workspace."}, status_code=403
                    )(scope, receive, send)
                    return
                workspace = hashlib.sha256(token.encode()).hexdigest()
                history = getattr(self.application.state, "conversations", None)
                try:
                    if history is None:
                        raise HTTPException(503, "Guest workspace temporarily unavailable.")
                    await history.admit_guest(workspace, category)
                except HTTPException as exc:
                    await JSONResponse(
                        {"detail": exc.detail}, status_code=exc.status_code, headers=exc.headers
                    )(scope, receive, send)
                    return
                except SQLAlchemyError:
                    await JSONResponse(
                        {"detail": "Guest workspace temporarily unavailable."}, status_code=503
                    )(scope, receive, send)
                    return
                scope = {**scope, "state": {**scope.get("state", {}), "guest_workspace": workspace}}
            elif not token or not hmac.compare_digest(
                hashlib.sha256(token.encode()).hexdigest(), self.digest
            ):
                await JSONResponse(
                    {"detail": "Workspace credential required."},
                    status_code=401,
                    headers={"Cache-Control": "no-store"},
                )(scope, receive, send)
                return
            original_send = send

            async def send_private(message):
                if message["type"] == "http.response.start":
                    headers = [
                        (k, v)
                        for k, v in message.get("headers", [])
                        if k.lower() != b"cache-control"
                    ]
                    message = {
                        **message,
                        "headers": [*headers, (b"cache-control", b"private, no-store")],
                    }
                await original_send(message)

            send = send_private
        await self.app(scope, receive, send)


def dispatch(cid, rid):
    import boto3
    from botocore.config import Config

    try:
        boto3.client(
            "lambda",
            config=Config(connect_timeout=2, read_timeout=3, retries={"total_max_attempts": 1}),
        ).invoke(
            FunctionName=os.environ["CLOUD_WORKER_NAME"],
            InvocationType="Event",
            Payload=json.dumps({"cid": str(cid), "rid": str(rid)}).encode(),
        )
    except Exception:
        # The request remains committed in Neon. Scheduled reconciliation can claim it.
        logging.getLogger(__name__).warning("cloud_dispatch_deferred")


def api():
    digest = configure()
    from app.main import create_app

    application = create_app()
    application.state.dispatch_run = dispatch
    # The adapter forwards a dynamic function-URL Host. Apply the local host policy
    # to its internal loopback hop, after checking cloud authentication and Origin.
    protected = application

    async def gateway(scope, receive, send):
        if scope["type"] == "http":
            headers = [(k, v) for k, v in scope["headers"] if k.lower() != b"host"]
            scope = {**scope, "headers": [*headers, (b"host", b"localhost")]}
        await protected(scope, receive, send)

    return CORSMiddleware(
        WorkspaceAccess(gateway, digest, application),
        allow_origins=json.loads(os.environ["API_BROWSER_ORIGINS"]),
        allow_methods=["GET", "POST", "PATCH", "PUT", "DELETE"],
        allow_headers=["Authorization", "Content-Type", "Last-Event-ID"],
        expose_headers=["X-Run-ID", "Retry-After"],
        max_age=600,
    )


async def work(event):
    from app.agents.dependencies import get_orchestrator, get_trusted_filters
    from app.agents.state import OrchestrationRequest
    from app.api.v1.streams import execute
    from app.core.config import get_settings
    from app.db.session import create_database
    from app.documents.dependencies import get_document_retriever
    from app.generation.dependencies import get_response_service
    from app.retrieval.dependencies import get_ticket_store
    from app.services.conversations import ConversationService

    settings = get_settings()
    engine, sessions = create_database(settings)
    history = ConversationService(sessions, settings, workspace=None)
    try:
        if event == {"maintenance": True}:
            await history.maintenance()
            for cid, rid in await history.pending_cloud_runs():
                dispatch(cid, rid)
            return
        cid, rid = UUID(event["cid"]), UUID(event["rid"])
        claimed = await history.claim_cloud_run(cid, rid)
        if claimed is None:
            return
        row, options = claimed

        async def invoke():
            return await get_orchestrator().run(
                OrchestrationRequest.model_validate(options),
                get_ticket_store(),
                get_response_service(),
                trusted_filters=get_trusted_filters(),
                document_retriever=get_document_retriever(),
                run_id=str(rid),
            )

        await execute(history, cid, rid, invoke, initial=row)
    finally:
        await engine.dispose()


def handler(event, context):
    configure()
    asyncio.run(work(event))
