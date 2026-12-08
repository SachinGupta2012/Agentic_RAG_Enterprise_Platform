import { expect, it } from "vitest";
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
