import { expect, test } from "@playwright/test";

test("cancel affects the backend run only after acknowledgement", async ({
  page,
}) => {
  const id = "c",
    rid = "r",
    trace = "t";
  let cancelled = false;
  const entry = {
    id,
    title: "Cancellation test",
    created_at: new Date().toISOString(),
    expires_at: new Date(Date.now() + 86400000).toISOString(),
  };
  await page.route("**/api/v1/**", async (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path.endsWith("/cancel")) {
      cancelled = true;
      await page.evaluate(() =>
        window.dispatchEvent(new Event("fixture-cancel")),
      );
      return route.fulfill({ json: { requested: true, status: "running" } });
    }
    if (path.endsWith("/history"))
      return route.fulfill({
        json: {
          ...entry,
          messages: cancelled
            ? [
                {
                  id: "u",
                  role: "user",
                  sequence: 1,
                  content: "Inspect the job",
                  run_id: rid,
                  trace_id: trace,
                  status: "cancelled",
                },
              ]
            : [],
        },
      });
    return route.fulfill({ json: [entry] });
  });
  await page.addInitScript(() => {
    const other = window.fetch;
    window.fetch = async (...args) => {
      if (!String(args[0]).endsWith("/messages/stream")) return other(...args);
      await new Promise<void>((resolve) =>
        window.addEventListener("fixture-connect", () => resolve(), {
          once: true,
        }),
      );
      let sequence = 0;
      const stream = new ReadableStream({
        start(ctrl) {
          const emit = (type: string, data: object) => {
            sequence++;
            const event = {
              type,
              data,
              sequence,
              version: 1,
              run_id: "r",
              trace_id: "t",
              conversation_id: "c",
              event_id: "r:" + sequence,
            };
            ctrl.enqueue(
              new TextEncoder().encode(
                "id: " +
                  event.event_id +
                  "\nevent: " +
                  type +
                  "\ndata: " +
                  JSON.stringify(event) +
                  "\n\n",
              ),
            );
          };
          emit("run.accepted", {});
          emit("workflow.started", { node: "retrieval" });
          window.addEventListener(
            "fixture-cancel",
            () => {
              emit("cancellation.requested", {});
              emit("run.cancelled", {});
              ctrl.close();
            },
            { once: true },
          );
        },
      });
      return new Response(stream, {
        headers: { "Content-Type": "text/event-stream", "X-Run-ID": "r" },
      });
    };
  });
  await page.goto("/chat/c");
  const input = page.getByLabel("Message", { exact: true });
  await input.press("Enter");
  await expect(page.locator("article.user")).toHaveCount(0);
  await input.fill("Inspect");
  await input.press("Shift+Enter");
  await input.pressSequentially("the job");
  await expect(input).toHaveValue("Inspect\nthe job");
  await input.press("Enter");
  await expect(input).toHaveValue("");
  await expect(page.locator("article.user p")).toHaveText("Inspect\nthe job");
  const assistant = page.locator("article.user + article.assistant");
  await expect(assistant.getByRole("status")).toContainText("Connecting");
  await input.fill("A follow-up draft");
  await input.press("Enter");
  await expect(page.locator("article.user")).toHaveCount(1);
  await page.evaluate(() => window.dispatchEvent(new Event("fixture-connect")));
  await expect(assistant.getByRole("status")).toContainText("retrieval");
  await expect(assistant.getByText("Workflow stages")).toBeVisible();
  await expect(
    assistant.getByRole("button", { name: "Stop generating" }),
  ).toHaveCount(0);
  await page
    .locator(".compose")
    .getByRole("button", { name: "Stop generating" })
    .click();
  await expect(page.locator("article.user")).toContainText("cancelled");
  await expect(page.getByRole("button", { name: "Regenerate" })).toBeVisible();
  await expect(input).toHaveValue("A follow-up draft");
  expect(cancelled).toBe(true);
});
