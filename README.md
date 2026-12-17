# Enterprise Support Intelligence Platform

Support Desk is a retrieval-augmented generation (RAG) application for answering support questions from historical tickets and technical documentation. Ask a question in chat, open a citation to inspect the supporting passage, or search either collection directly. For example, you can ask how to check a Kubernetes Job’s status and logs, then compare the answer with the commands in the cited guide.

[Open the hosted workspace](https://agentic-rag-enterprise-platform.vercel.app)

## How it works

1. **Prepare the sources.** The ticket pipeline preprocesses historical cases and separates retrieval data from evaluation data. The document pipeline parses PDF, DOCX, PPTX, TXT, and HTML files. It stores chunks with source, title, section, and position metadata so a citation can point back to the passage.
2. **Retrieve evidence.** LangGraph routes the question to tickets, documents, or both. Each Qdrant collection combines 384-dimensional MiniLM-L6-v2 embeddings with BM25 keyword search. Ticket search merges results using Reciprocal Rank Fusion. Document search also diversifies candidates with Maximal Marginal Relevance and reranks them with Jina Reranker v2.
3. **Generate and check the answer.** Groq produces a structured response. The workflow checks claims against cited evidence and checks coverage of the request. When evidence is missing or conflicting, it can make one recovery attempt. A response can answer the supported parts, identify a gap, or ask for clarification.
4. **Deliver and reopen the conversation.** Server-Sent Events (SSE) report workflow progress. Validated answer text is delivered after PostgreSQL commits the result. Reconnecting to a saved turn replays its events. The hosted workspace keeps each browser’s history separate and supports feedback, deletion, and a default 90-day retention period.

## Technology

| Layer | Implementation |
| --- | --- |
| Frontend | React, TypeScript, Vite, Tailwind CSS, TanStack Query, and React Router |
| API and orchestration | Python, FastAPI, Pydantic, LangGraph, and Groq |
| Retrieval and storage | Qdrant for tickets and documents, optional Valkey for rerank caching, and PostgreSQL on Neon for conversations, citations, workflow runs, and feedback |
| Observability | OpenTelemetry traces for retrieval, generation, QA, storage, and streaming. The local Collector can export to Langfuse and Grafana Cloud. |
| Deployment and CI | Vercel frontend, AWS Lambda streaming API and private worker, GitHub Actions, and CloudFormation |
| Testing | pytest for backend and persistence behavior, Vitest for frontend logic, and Playwright for browser workflows |

## Run locally

Use Python 3.11 or 3.12, `uv`, and Node.js 22 with npm. Run the following from the repository root in PowerShell.

```powershell
uv sync --locked --extra retrieval --extra documents --extra orchestration --extra dev
if (!(Test-Path .env)) { Copy-Item .env.example .env }
```

The full chat workspace uses the following settings in the root `.env`.

| Setting | Value for local chat |
| --- | --- |
| `PERSISTENCE_ENABLED` and `ORCHESTRATION_ENABLED` | Set both to `true`. |
| `DATABASE_URL` and `DATABASE_DIRECT_URL` | Use the pooled Neon connection for the API and the direct connection for migrations. Select your development schema with `DATABASE_SCHEMA`. |
| `QDRANT_URL` and `QDRANT_API_KEY` | Use a cluster with populated ticket and document collections. The defaults are `support_tickets_v1` and `support_documents_v2`. |
| `GROQ_API_KEY` and `JINA_API_KEY` | Supply the backend keys for generation and document reranking. |

If you are starting with empty collections, follow the ingestion guide to prepare and index your sources. It includes dry-run commands for previewing the records. [Ingestion guide](docs/02_INGESTION_ENGINE.md) · [Environment reference](docs/05_ENVIRONMENT_VARIABLES.md)

**Terminal 1 — migrate the development database and start the API**

```powershell
uv run --no-sync alembic upgrade head
uv run --no-sync python scripts/serve.py
```

**Terminal 2 — start the frontend from the repository root**

```powershell
cd frontend
npm.cmd ci
npm.cmd run dev
```

Open the URL printed by Vite, usually `http://localhost:5173`. Vite forwards local API requests to port 8000. You can also explore the endpoints through [local API docs](http://127.0.0.1:8000/docs).

## Project guides

| To understand or change | Start here |
| --- | --- |
| Graph routing, recovery, and answer safeguards | [Orchestration](docs/03_NODE_INTELLIGENCE.md) · [Guardrails](docs/08_GUARDRAILS.md) |
| Retrieval quality, metrics, and benchmark scope | [Evaluations](docs/10_EVALS.md) · [Evaluation pipeline](docs/11_EVALS_PIPELINE.md) |
| Chat, evidence inspection, and saved history | [Frontend](docs/14_FRONTEND_APPLICATION.md) · [Persistence](docs/13_DURABLE_PERSISTENCE.md) |
| Tracing, monitoring, and hosted deployment | [Observability](docs/04_TRACING_AND_OBSERVABILITY.md) · [Deployment and CI/CD](docs/15_DEPLOYMENT_AND_CICD.md) |
