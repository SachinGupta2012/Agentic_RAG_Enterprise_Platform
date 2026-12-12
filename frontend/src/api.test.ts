import { expect, it, vi } from "vitest";
import { readFrames } from "./api";
const frame = (i: number) =>
  "id: r:" +
  i +
  "\r\nevent: answer.delta\r\ndata: " +
  JSON.stringify({
    version: 1,
    run_id: "r",
    sequence: i,
    event_id: "r:" + i,
    type: "answer.delta",
    data: { text: "héllo" },
  }) +
  "\r\n\r\n";
async function decode(text: string) {
  const bytes = new TextEncoder().encode(text);
  const stream = new ReadableStream<Uint8Array>({
    start(c) {
      for (const b of bytes) c.enqueue(Uint8Array.of(b));
      c.close();
    },
  });
  const out = [];
  for await (const f of readFrames(stream)) out.push(f.data.text);
  return out;
}
it("reassembles fragmented UTF-8 and ignores duplicate events and heartbeat comments", async () => {
  expect(
    await decode(": heartbeat\r\n\r\n" + frame(1) + frame(1) + frame(2)),
  ).toEqual(["héllo", "héllo"]);
});
it("detects missing events", async () => {
  await expect(decode(frame(2))).rejects.toThrow("interrupted");
});

it("starts a hosted guest without signing in and reuses its secret across reloads", async () => {
  const storage = new Map<string, string>();
  vi.stubEnv("VITE_API_ORIGIN", "https://support.example");
  vi.stubGlobal("localStorage", {
    getItem: (key: string) => storage.get(key) ?? null,
    setItem: (key: string, value: string) => storage.set(key, value),
  });
  vi.stubGlobal("navigator", {});
  const network = vi.fn(async (_url: string, options: RequestInit) =>
    new Response(new Headers(options.headers).get("Authorization")));
  vi.stubGlobal("fetch", network);
  try {
    const visit = async () => {
      vi.resetModules();
      const api = await import("./api");
      return (await api.apiFetch(api.base + "/conversations")).text();
    };
    const first = await visit();
    expect(first).toMatch(/^Bearer guest\.[0-9a-f]{64}$/);
    expect(await visit()).toBe(first);
    storage.clear();
    expect(await visit()).not.toBe(first);
    const api = await import("./api");
    await expect(api.apiFetch("https://other.example")).rejects.toThrow("destination");
    expect(network).toHaveBeenCalledTimes(3);
  } finally {
    vi.unstubAllGlobals();
    vi.unstubAllEnvs();
    vi.resetModules();
  }
});
