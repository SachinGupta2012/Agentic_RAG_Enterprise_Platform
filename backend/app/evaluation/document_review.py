"""Local-only browser interface for blinded document relevance review."""

from __future__ import annotations

import os
import threading
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, Response
from pydantic import BaseModel, Field, field_validator

from app.evaluation.jsonl import read_jsonl, write_jsonl

ReviewKind = Literal["primary", "secondary"]

_REVIEW_FILES: dict[ReviewKind, str] = {
    "primary": "relevance_review_primary.jsonl",
    "secondary": "relevance_review_secondary.jsonl",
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
        temporary = self.path.with_name(f".{self.path.name}.{uuid.uuid4().hex}.tmp")
        try:
            write_jsonl(temporary, rows)
            os.replace(temporary, self.path)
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
    ui.kind.textContent = state.review_kind === 'primary' ? 'Primary reviewer' : 'Independent secondary reviewer';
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
