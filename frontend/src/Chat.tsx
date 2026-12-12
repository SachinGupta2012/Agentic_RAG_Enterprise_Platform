import { Fragment, useState, useRef, useEffect, useLayoutEffect } from "react";
import { Link, useParams, useNavigate } from "react-router-dom";
import { useQueryClient, useInfiniteQuery } from "@tanstack/react-query";
import {
  Activity,
  Layers3,
  ArrowUp,
  LoaderCircle,
  Square,
  Check,
  BookOpen,
  Ticket,
  ChevronDown,
  X,
  ArrowUpRight,
} from "lucide-react";
import { Answer, CopyButton } from "./Answer";
import { answerText } from "./outcome";
import {
  base,
  apiFetch,
  request,
  reason,
  readFrames,
  type Evidence,
  type History,
  type Message,
} from "./api";
import { Modal, date, errorText } from "./shared";
import { Button } from "./components/ui/button";
import { Skeleton } from "./components/ui/skeleton";

function ConversationLoading() {
  const [tip, setTip] = useState(true);
  return (
    <div className="loading-view">
      <div className="load-banner" role="status">
        <LoaderCircle className="spin" />
        Loading conversation…
      </div>
      <div className="loading-messages" aria-hidden="true">
        {[1, 2].map((n) => (
          <div className="skeleton-message" key={n}>
            <Skeleton className="sk-avatar" />
            <div>
              <Skeleton className="sk-name" />
              <Skeleton className="sk-body" />
            </div>
          </div>
        ))}
      </div>
      {tip && (
        <div className="loading-tip">
          <BookOpen />
          <div>
            <strong>While your conversation loads</strong>
            <p>Find a source directly in your workspace.</p>
            <div className="link-chips">
              <Link to="/search/documents">Search documents</Link>
              <Link to="/search/tickets">Search tickets</Link>
            </div>
          </div>
          <button
            aria-label="Dismiss loading tip"
            onClick={() => setTip(false)}
          >
            <X />
          </button>
        </div>
      )}
    </div>
  );
}

type Stage = { sequence: number; node: string; finished: boolean };
const stageTitles: Record<string, string> = {
  triage: "Classify the request",
  retrieval: "Search for evidence",
  investigation: "Check evidence gaps",
  resolution: "Prepare the answer",
  qa: "Verify the answer",
};
const suggestions = [
  "How does a pending Kubernetes Pod get assigned to a node?",
  "How do I check a Job’s status and read its logs?",
  "What did support recommend for a browser login issue?",
];
export function ChatRoute({ open }: { open: (s: Evidence[]) => void }) {
  const { id } = useParams();
  return <Chat key={id} id={id!} open={open} />;
}
type Pending = {
  key: string;
  query: string;
  context: boolean;
  regenerate?: string;
};
const historyPageSize = 50;
function Chat({ id, open }: { id: string; open: (s: Evidence[]) => void }) {
  const cache = useQueryClient(),
    navigate = useNavigate(),
    path = "/conversations/" + id;
  const hist = useInfiniteQuery({
    queryKey: ["history", id],
    initialPageParam: 0,
    queryFn: ({ pageParam }) =>
      request<History>(path + "/history?offset=" + pageParam),
    getNextPageParam: (p, ps) =>
      p.messages.length === historyPageSize
        ? ps.length * historyPageSize
        : undefined,
  });
  const metadata = hist.data?.pages[0],
    messages = hist.data?.pages.flatMap((p) => p.messages) ?? [];
  const [q, setQ] = useState(""),
    [context, setContext] = useState(true),
    [busy, setBusy] = useState(false),
    [err, setErr] = useState("");
  const [live, setLive] = useState(""),
    [progress, setProgress] = useState(""),
    [rid, setRid] = useState(""),
    [ev, setEv] = useState<Evidence[]>([]);
  const [stages, setStages] = useState<Stage[]>([]);
  const [trace, setTrace] = useState("");
  const input = useRef<HTMLTextAreaElement>(null);
  const [pending, setPending] = useState<Pending | null>(null);
  const turnStorage = "support.turn." + id;
  const [recoveryKey, setRecoveryKey] = useState(() => sessionStorage.getItem(turnStorage));
  const autoRecovered = useRef(false);
  const [stopping, setStopping] = useState(false);
  const [closedForCancellation, setClosedForCancellation] = useState(false);
  const timingsKey = ["history", id, "delivery-timings"];
  const timings = cache.getQueryData<Record<string, string>>(timingsKey) || {};
  const thread = useRef<HTMLDivElement>(null),
    follow = useRef(true),
    cursor = useRef(0),
    controller = useRef<AbortController | null>(null),
    generation = useRef(0);
  useEffect(
    () => () => {
      generation.current++;
      controller.current?.abort();
    },
    [],
  );
  useLayoutEffect(() => {
    if (thread.current && follow.current)
      thread.current.scrollTop = thread.current.scrollHeight;
  }, [pending, busy, live, progress, messages.length, err]);
  useEffect(() => {
    if (!metadata) return;
    let handle: ReturnType<typeof setTimeout>;
    const expire = () => {
      const remaining = Date.parse(metadata.expires_at) - Date.now();
      if (remaining > 0) {
        handle = setTimeout(expire, Math.min(remaining, 2_147_000_000));
      } else {
        sessionStorage.removeItem(turnStorage);
        cache.removeQueries({ queryKey: ["history", id] });
        void cache.invalidateQueries({ queryKey: ["conversations"] });
        navigate("/chat", { replace: true });
      }
    };
    expire();
    return () => clearTimeout(handle);
  }, [metadata?.expires_at, id, cache, navigate]);
  useEffect(() => {
    if (metadata && recoveryKey && !autoRecovered.current) {
      autoRecovered.current = true;
      void deliver(null, "", false, recoveryKey);
    }
  }, [metadata, recoveryKey]);
  async function deliver(p: Pending | null, known = "", resume = false, lookup = "") {
    if (controller.current) return;
    follow.current = true;
    if (known)
      performance.mark("support.stream.reconnect", {
        detail: { run_id: known },
      });
    const attempt = ++generation.current;
    let observedRun = known;
    const ac = new AbortController();
    controller.current = ac;
    setBusy(true);
    setStopping(false);
    setErr("");
    setProgress("Connecting…");
    if (!resume) {
      setClosedForCancellation(false);
      cursor.current = 0;
      setLive("");
      setEv([]);
      setRid(known);
      setStages([]);
      setTrace("");
      setPending(p);
    }
    const start = performance.now();
    let first: number | undefined,
      firstText: number | undefined,
      completed = false;
    try {
      const r = await apiFetch(
        base +
          path +
          (known ? "/runs/" + known + "/events" :
            lookup ? "/requests/" + lookup + "/events" : "/messages/stream"),
        {
          method: known || lookup ? "GET" : "POST",
          signal: ac.signal,
          headers: {
            "Content-Type": "application/json",
            ...(known && cursor.current
              ? { "Last-Event-ID": known + ":" + cursor.current }
              : {}),
          },
          body: known || lookup
            ? undefined
            : JSON.stringify({
                idempotency_key: p!.key,
                request: { query: p!.query },
                use_context: p!.context,
                regenerate: p!.regenerate,
              }),
        },
      );
      if (lookup && r.status === 404)
        throw Error("This turn has not been saved yet. Retry delivery or resend the original question.");
      if (!r.ok || !r.body) throw Error(await reason(r));
      const run = r.headers.get("X-Run-ID") || known;
      performance.mark("support.stream.headers", {
        detail: { run_id: run, elapsed_ms: performance.now() - start },
      });
      observedRun = run;
      setRid(run);
      for await (const f of readFrames(r.body, cursor.current)) {
        if (f.conversation_id !== id || f.run_id !== run)
          throw Error("Invalid stream correlation.");
        cursor.current = f.sequence;
        setTrace(f.trace_id);
        const node = f.data.node;
        if (
          node &&
          (f.type === "workflow.started" || f.type === "workflow.completed")
        ) {
          setStages((list) => {
            const last = list.at(-1);
            if (
              f.type === "workflow.completed" &&
              last &&
              !last.finished &&
              last.node === node
            )
              return [...list.slice(0, -1), { ...last, finished: true }];
            return [
              ...list,
              {
                node,
                sequence: f.sequence,
                finished: f.type === "workflow.completed",
              },
            ];
          });
        }
        if (first === undefined) {
          first = performance.now() - start;
          performance.mark("support.stream.first-event", {
            detail: { run_id: run, trace_id: f.trace_id, elapsed_ms: first },
          });
        }
        if (f.type === "run.cancelled")
          performance.mark("support.stream.cancelled", {
            detail: { run_id: run, trace_id: f.trace_id },
          });
        if (f.type === "answer.ready") {
          setClosedForCancellation(true);
          setEv(f.data.sources || []);
        }
        if (f.type === "cancellation.requested") setStopping(true);
        if (f.type === "answer.delta") {
          if (firstText === undefined) {
            firstText = performance.now() - start;
            requestAnimationFrame(() =>
              requestAnimationFrame(() => {
                if (generation.current === attempt)
                  performance.mark(
                    "support.stream.first-answer-paint-opportunity",
                    {
                      detail: {
                        run_id: run,
                        elapsed_ms: performance.now() - start,
                      },
                    },
                  );
              }),
            );
            performance.mark("support.stream.first-answer", {
              detail: {
                run_id: run,
                trace_id: f.trace_id,
                elapsed_ms: firstText,
              },
            });
          }
          setLive((t) => t + (f.data.text || ""));
        }
        if (f.type !== "answer.delta")
          setProgress(
            f.data.node
              ? f.data.node +
                  " · " +
                  (f.type.endsWith("started") ? "running" : "finished")
              : (
                  {
                    "run.accepted": "Workflow triggered",
                    "answer.ready": "Delivering verified answer",
                    "cancellation.requested": "Cancellation requested",
                    "run.completed": "Workflow completed",
                    "run.cancelled": "Request cancelled",
                    "run.failed": "Workflow failed",
                    "run.interrupted": "Workflow interrupted",
                  } as Record<string, string>
                )[f.type] || f.type.replaceAll(".", " "),
          );
        if (
          [
            "run.failed",
            "run.cancelled",
            "run.interrupted",
            "run.completed",
          ].includes(f.type)
        ) {
          completed = true;
          setClosedForCancellation(true);
          break;
        }
      }
      if (!completed)
        throw Error("Delivery interrupted. Reconnect to recover this run.");
      const elapsed = performance.now() - start;
      performance.mark("support.stream.delivery-ended", {
        detail: { run_id: run, elapsed_ms: elapsed },
      });
      cache.setQueryData<Record<string, string>>(timingsKey, (previous) => ({
        ...previous,
        [run]: [
          first !== undefined && "First event " + Math.round(first) + " ms",
          firstText !== undefined &&
            "First answer " + Math.round(firstText) + " ms",
          "Delivery " + Math.round(elapsed) + " ms",
        ]
          .filter(Boolean)
          .join(" · "),
      }));
      // A later turn can be beyond the last loaded page of persisted history.
      let history = await hist.refetch({ throwOnError: true });
      while (
        !ac.signal.aborted &&
        history.data?.pages.at(-1)?.messages.length === historyPageSize &&
        !history.data.pages.some((page) =>
          page.messages.some(
            (m) =>
              m.run_id === run &&
              m.status !== "running" &&
              (m.role === "assistant" || m.status !== "completed"),
          ),
        )
      )
        history = await hist.fetchNextPage({ throwOnError: true });
      void cache.invalidateQueries({ queryKey: ["conversations"] });
      setLive("");
      setRid("");
      setPending(null);
      sessionStorage.removeItem(turnStorage);
      setRecoveryKey(null);
      setErr("");
    } catch (x) {
      if (!ac.signal.aborted) {
        if (completed) {
          cursor.current = 0;
          setLive("");
        }
        performance.mark("support.stream.interrupted", {
          detail: { run_id: observedRun || null },
        });
        setErr(errorText(x));
      }
    } finally {
      if (generation.current === attempt) {
        controller.current = null;
        setBusy(false);
      }
    }
  }
  function send(query: string, regenerate?: string) {
    if (!metadata || controller.current || query.trim().length < 3) return;
    if (!regenerate) setQ("");
    if (!regenerate && pending?.query === query && !pending.regenerate) {
      void deliver(pending, rid, true);
      return;
    }
    const p = { key: (!regenerate && recoveryKey) || crypto.randomUUID(), query, context, regenerate };
    autoRecovered.current = true;
    sessionStorage.setItem(turnStorage, p.key);
    void deliver(p);
  }
  async function cancel() {
    setStopping(true);
    try {
      await request(path + "/runs/" + rid + "/cancel", "POST");
    } catch (x) {
      setStopping(false);
      setErr(errorText(x));
    }
  }
  const savedUser = messages.some((m) => m.role === "user" && m.run_id === rid);
  const savedAnswer = messages.some(
    (m) => m.role === "assistant" && m.run_id === rid,
  );
  const activeAssistant = (busy || err) && !savedAnswer && (
    <article
      className="message assistant active-turn"
      aria-label="Assistant response"
    >
      <div className="kicker">Support Desk</div>
      {busy && (
        <div className="workflow-card">
          <div className="workflow-title">
            <Activity /> Support Desk workflow
          </div>
          <span role="status" className="stream-status">
            <LoaderCircle className="spin" />
            {progress}
          </span>
          {!!stages.length && (
            <details open>
              <summary>
                Workflow stages <ChevronDown />
              </summary>
              <ol>
                {stages.map((s) => (
                  <li key={s.sequence}>
                    {s.finished ? (
                      <Check className="step-done" />
                    ) : (
                      <LoaderCircle className="spin" />
                    )}
                    <span>{stageTitles[s.node] || s.node}</span>
                    <small>{s.finished ? "Finished" : "Started"}</small>
                  </li>
                ))}
              </ol>
            </details>
          )}
          {trace && (
            <details>
              <summary>
                View trace details <ChevronDown />
              </summary>
              <small>
                Run {rid}
                <br />
                Trace {trace}
              </small>
            </details>
          )}
        </div>
      )}
      {live && <Answer text={live} sources={ev} open={open} />}
      {err && (
        <div className="delivery-error">
          <p role="alert">{err}</p>
          {!busy && (rid || pending || recoveryKey) && (
            <Button
              variant="outline"
              onClick={() => deliver(pending, rid, true, pending ? "" : recoveryKey || "")}
            >
              Retry delivery
            </Button>
          )}
        </div>
      )}
    </article>
  );
  return (
    <section className="chat">
      <header className="chathead">
        <div>
          <small>Conversation</small>
          <h2>{metadata?.title || "New conversation"}</h2>
        </div>
      </header>
      <div
        className="thread"
        ref={thread}
        onScroll={(e) => {
          const el = e.currentTarget;
          follow.current =
            el.scrollHeight - el.scrollTop - el.clientHeight < 64;
        }}
      >
        {hist.error && <p role="alert">{errorText(hist.error)}</p>}
        {hist.isPending && <ConversationLoading />}
        {metadata && !messages.length && !busy && !pending && (
          <div className="welcome compact">
            <span className="heroicon">
              <Layers3 />
            </span>
            <h1>How can I help?</h1>
            <p>Ask a support question to search your knowledge sources.</p>
            <div className="suggestions" aria-label="Suggested questions">
              {suggestions.map((s, i) => (
                <button
                  key={s}
                  onClick={() => {
                    setQ(s);
                    input.current?.focus();
                  }}
                >
                  {i === 2 ? <Ticket /> : <BookOpen />}
                  <span>{s}</span>
                  <ArrowUpRight />
                </button>
              ))}
            </div>
          </div>
        )}
        {messages.map((m) => (
          <Fragment key={m.id}>
            <article className={"message " + m.role}>
              <div className="kicker">
                {m.role === "user" ? "You" : "Support Desk"}
              </div>
              {m.role === "user" ? (
                <>
                  <p>{m.content}</p>
                  {m.status === "running" &&
                    !busy &&
                    m.trace_id &&
                    !(err && rid === m.run_id) && (
                      <button onClick={() => deliver(null, m.run_id)}>
                        Reconnect to run
                      </button>
                    )}
                  {["interrupted", "failed", "cancelled"].includes(
                    m.status,
                  ) && (
                    <>
                      <small>
                        {m.status === "cancelled"
                          ? "Request cancelled."
                          : m.status === "interrupted"
                            ? "Execution was interrupted before the answer was saved."
                            : "The request failed before an answer was saved."}
                      </small>
                      <Button
                        variant="ghost"
                        disabled={busy}
                        onClick={() => send(m.content, m.run_id)}
                      >
                        Regenerate
                      </Button>
                    </>
                  )}
                </>
              ) : (
                <>
                  {!!m.result?.result.counters?.answered_parts &&
                    !!(
                      m.result.result.counters.unanswered_parts ||
                      m.result.result.counters.partial_parts
                    ) && <small>Partial answer</small>}
                  <Answer
                    text={answerText(m)}
                    sources={m.result?.result.response?.sources || []}
                    open={open}
                  />
                  <footer className="answer-footer">
                    <div className="actions">
                      <CopyButton text={answerText(m)} label="Copy answer" />
                      <Feedback m={m} path={path} />
                      {messages.some(
                        (u) => u.role === "user" && u.run_id === m.run_id,
                      ) && (
                        <Button
                          variant="ghost"
                          disabled={busy}
                          onClick={() =>
                            send(
                              messages.find(
                                (u) =>
                                  u.role === "user" && u.run_id === m.run_id,
                              )!.content,
                              m.run_id,
                            )
                          }
                        >
                          Regenerate
                        </Button>
                      )}
                    </div>
                    {m.result && (
                      <details>
                        <summary>
                          <Activity />
                          Workflow · {m.result.result.outcome} ·{" "}
                          {Math.round(m.result.result.total_latency_ms)} ms
                        </summary>
                        <small>
                          Run {m.run_id}
                          <br />
                          Trace {m.trace_id || "Unavailable"}
                          <br />
                          {m.result.result.reason}
                        </small>
                        {m.result.result.events.map((e, i) => (
                          <p key={i}>
                            {e.node} · {e.duration_ms} ms
                          </p>
                        ))}
                        {Object.entries(m.result.result.counters || {}).map(
                          ([name, count]) => (
                            <small key={name}>
                              {name.replaceAll("_", " ")} · {count}{" "}
                            </small>
                          ),
                        )}
                      </details>
                    )}
                    {timings[m.run_id] && (
                      <small className="delivery-timing">
                        {timings[m.run_id]}
                      </small>
                    )}
                  </footer>
                </>
              )}
            </article>
            {m.role === "user" && m.run_id === rid && activeAssistant}
          </Fragment>
        ))}
        {hist.hasNextPage && (
          <button onClick={() => hist.fetchNextPage()}>
            Load more messages
          </button>
        )}
        {pending && !savedUser && (
          <article className="message user">
            <div className="kicker">You</div>
            <p>{pending.query}</p>
          </article>
        )}
        {!savedUser && activeAssistant}
      </div>
      <div className="compose">
        <form
          onSubmit={(e) => {
            e.preventDefault();
            send(q);
          }}
        >
          <textarea
            ref={input}
            aria-label="Message"
            placeholder="Ask a support question…"
            value={q}
            onChange={(e) => setQ(e.target.value)}
            onKeyDown={(e) => {
              if (
                e.key !== "Enter" ||
                e.shiftKey ||
                e.nativeEvent.isComposing ||
                e.nativeEvent.keyCode === 229
              )
                return;
              e.preventDefault();
              if (!busy && !e.repeat && q.trim().length >= 3)
                e.currentTarget.form?.requestSubmit();
            }}
            minLength={3}
            maxLength={2000}
            required
          />
          <footer>
            <label>
              <input
                type="checkbox"
                checked={context}
                onChange={(e) => setContext(e.target.checked)}
              />{" "}
              Use conversation context
            </label>
            <div className="compose-actions">
              {busy && !closedForCancellation && (
                <button
                  type="button"
                  className="stop-run"
                  disabled={!rid || stopping}
                  onClick={cancel}
                >
                  <Square aria-hidden="true" />
                  {stopping ? "Stopping…" : "Stop generating"}
                </button>
              )}
              <Button disabled={!metadata || busy || q.trim().length < 3}>
                Send <ArrowUp />
              </Button>
            </div>
          </footer>
        </form>
        {metadata && <small>History expires {date(metadata.expires_at)}</small>}
      </div>
    </section>
  );
}
function Feedback({ m, path }: { m: Message; path: string }) {
  const [show, set] = useState(false),
    [positive, vote] = useState(m.feedback?.positive ?? true),
    [comment, edit] = useState(m.feedback?.comment || ""),
    [status, setStatus] = useState("");
  return (
    <>
      <Button variant="ghost" onClick={() => set(true)}>
        {m.feedback || status === "Saved" ? "Edit feedback" : "Feedback"}
      </Button>
      {show && (
        <Modal title="Answer feedback" close={() => set(false)}>
          <label>
            Rating
            <select
              value={positive ? "positive" : "negative"}
              onChange={(e) => vote(e.target.value === "positive")}
            >
              <option value="positive">Positive</option>
              <option value="negative">Negative</option>
            </select>
          </label>
          <textarea
            aria-label="Correction reason"
            placeholder="Optional correction reason"
            maxLength={1000}
            value={comment}
            onChange={(e) => edit(e.target.value)}
          />
          <Button
            onClick={async () => {
              try {
                await request(path + "/messages/" + m.id + "/feedback", "PUT", {
                  positive,
                  comment,
                });
                setStatus("Saved");
                set(false);
              } catch (x) {
                setStatus(errorText(x));
              }
            }}
          >
            Save feedback
          </Button>
          <p role="status">{status}</p>
        </Modal>
      )}
    </>
  );
}
