const configuredOrigin = import.meta.env.VITE_API_ORIGIN?.replace(/\/$/, "") || "";
if (configuredOrigin && !/^https:\/\/[a-z0-9.-]+$/.test(configuredOrigin))
  throw new Error("VITE_API_ORIGIN must be an HTTPS origin.");
export const hosted = Boolean(configuredOrigin);
export const base = configuredOrigin + "/api/v1";
let browserCredential: Promise<string> | undefined;

function guestCredential(): Promise<string> {
  const load = () => {
    const key = "support.guest.v1";
    const existing = localStorage.getItem(key);
    if (existing && /^guest\.[0-9a-f]{64}$/.test(existing)) return existing;
    const bytes = crypto.getRandomValues(new Uint8Array(32));
    const token = "guest." + Array.from(bytes, b => b.toString(16).padStart(2, "0")).join("");
    localStorage.setItem(key, token);
    return token;
  };
  // Synchronize first use across tabs sharing the same browser profile.
  browserCredential ??= (navigator.locks
    ? navigator.locks.request("support.guest.v1", load)
    : Promise.resolve().then(load)).catch(() => {
      browserCredential = undefined;
      throw new Error("Allow site storage to use your private guest workspace.");
    });
  return browserCredential;
}

export async function apiFetch(url: string, init: RequestInit = {}) {
  const headers = new Headers(init.headers);
  if (hosted) {
    if (!url.startsWith(base + "/")) throw new Error("Unexpected API destination.");
    headers.set("Authorization", "Bearer " + await guestCredential());
  }
  return fetch(url, { ...init, headers, redirect: "error" });
}
export async function request<T>(
  path: string,
  method = "GET",
  body?: unknown,
): Promise<T> {
  const r = await apiFetch(base + path, {
    method,
    headers: { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!r.ok) throw new Error(await reason(r));
  return r.status === 204 ? (undefined as T) : r.json();
}
export async function reason(r: Response) {
  const value = await r.json().catch(() => ({}));
  const delay = r.headers.get("Retry-After");
  return (
    (typeof value.detail === "string"
      ? value.detail
      : "Request failed (" + r.status + ").") +
    (delay ? " Retry after " + delay + " seconds." : "")
  );
}
export type Evidence = {
  source_id?: string;
  source_record_id?: string;
  quote?: string;
  citation?: number;
  snippet?: string;
  title?: string;
  source?: string;
  section?: string;
  collection?: string;
  position?: number;
};
export type Result = {
  outcome: string;
  reason: string;
  run_id: string;
  total_latency_ms: number;
  events: { node: string; duration_ms: number }[];
  counters?: Record<string, number>;
  response: null | { answer: string; sources: Evidence[] };
};
export type Message = {
  id: string;
  role: string;
  sequence: number;
  content: string;
  run_id: string;
  trace_id: string | null;
  status: string;
  result: null | { message_id: string; result: Result };
  feedback: null | { positive: boolean; comment: string };
};
export type History = {
  id: string;
  title: string;
  expires_at: string;
  messages: Message[];
};
export type Conversation = {
  id: string;
  title?: string;
  expires_at: string;
  created_at: string;
};
const eventTypes = [
  "run.accepted",
  "workflow.started",
  "workflow.completed",
  "cancellation.requested",
  "answer.ready",
  "answer.delta",
  "run.completed",
  "run.failed",
  "run.cancelled",
  "run.interrupted",
] as const;
export type Frame = {
  version: 1;
  sequence: number;
  event_id: string;
  type: (typeof eventTypes)[number];
  run_id: string;
  trace_id: string;
  conversation_id: string;
  data: {
    text?: string;
    node?: string;
    sources?: Evidence[];
    reason?: string;
    outcome?: string;
    total_latency_ms?: number;
  };
};
export async function* readFrames(
  stream: ReadableStream<Uint8Array>,
  after = 0,
): AsyncGenerator<Frame> {
  const reader = stream.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  let seq = after;
  try {
    while (true) {
      const { done, value } = await reader.read();
      buffer += decoder.decode(value, { stream: !done });
      let match;
      while ((match = /\r?\n\r?\n/.exec(buffer))) {
        const raw = buffer.slice(0, match.index);
        buffer = buffer.slice(match.index + match[0].length);
        const lines = raw.split(/\r?\n/);
        const data = lines
          .filter((x) => x.startsWith("data:"))
          .map((x) => x.slice(5).trimStart())
          .join("\n");
        if (!data) continue;
        const frame: Frame = JSON.parse(data);
        if (
          frame.version !== 1 ||
          !eventTypes.includes(frame.type) ||
          !Number.isSafeInteger(frame.sequence) ||
          frame.event_id !== frame.run_id + ":" + frame.sequence ||
          !lines.includes("event: " + frame.type) ||
          !lines.includes("id: " + frame.event_id)
        )
          throw Error("Invalid stream event.");
        if (frame.sequence <= seq) continue;
        if (frame.sequence !== seq + 1)
          throw Error("Stream interrupted. Reconnect to recover.");
        seq = frame.sequence;
        yield frame;
      }
      if (done) break;
    }
  } finally {
    reader.releaseLock();
  }
}
