import { test, expect } from "@playwright/test";
for (const refresh of [false, true])
test(`recover delivery by ${refresh ? "refresh before headers" : "retry"}, inspect the saved citation, rate, reopen and purge`, async ({
  page,
}) => {
  const cid = "conversation",
    rid = "run",
    trace = "trace",
    source = {
      source_record_id: "DOC:abc",
      source_id: "S1",
      title: "Job guide",
      section: "Monitoring",
      quote: "Use the status command.",
    };
  const query = "How do I check a job?",
    answer = "Inspect the job. [DOC:abc]";
  const result = {
    run_id: rid,
    outcome: "answered",
    reason: "supported_claims",
    response: { answer, sources: [source] },
    total_latency_ms: 45,
    events: [{ node: "qa", duration_ms: 1 }],
  };
  const body = {
    id: cid,
    title: "Job status",
    created_at: "2026-01-01",
    expires_at: new Date(Date.now() + 86_400_000).toISOString(),
  };
  let committed = false,
    deleted = false,
    submits = 0,
    vote = null as null | { positive: boolean; comment: string };
  let turnKey = "";
  const events = [
    "run.accepted",
    "workflow.completed",
    "answer.ready",
    "answer.delta",
    "run.completed",
  ].map((type, i) => {
    const data = [
      {},
      { node: "qa" },
      { sources: [source] },
      { text: answer },
      { outcome: "answered" },
    ][i];
    return (
      "id: run:" +
      (i + 1) +
      "\nevent: " +
      type +
      "\ndata: " +
      JSON.stringify({
        version: 1,
        run_id: rid,
        conversation_id: cid,
        trace_id: trace,
        event_id: "run:" + (i + 1),
        sequence: i + 1,
        type,
        data,
      }) +
      "\n\n"
    );
  });
  await page.route("**/api/v1/**", async (route) => {
    const url = new URL(route.request().url()),
      path = url.pathname,
      method = route.request().method();
    if (path.endsWith("/messages/stream")) {
      submits++;
      turnKey = route.request().postDataJSON().idempotency_key;
      if (refresh) return route.abort("failed");
      return route.fulfill({
        headers: { "content-type": "text/event-stream", "x-run-id": rid },
        body: events.slice(0, 2).join(""),
      });
    }
    if (path.endsWith("/events")) {
      if (refresh) expect(path).toContain("/requests/" + turnKey + "/events");
      else expect(route.request().headers()["last-event-id"]).toBe("run:2");
      committed = true;
      return route.fulfill({
        headers: { "content-type": "text/event-stream", "x-run-id": rid },
        body: events.slice(refresh ? 0 : 2).join(""),
      });
    }
    if (path.endsWith("/feedback")) {
      vote = route.request().postDataJSON();
      return route.fulfill({ status: 204 });
    }
    if (method === "DELETE") {
      deleted = true;
      return route.fulfill({ status: 204 });
    }
    if (path.endsWith("/history"))
      return route.fulfill({
        json: {
          ...body,
          messages: committed
            ? [
                {
                  role: "user",
                  id: "u",
                  sequence: 1,
                  content: query,
                  run_id: rid,
                  status: "completed",
                  trace_id: trace,
                },
                {
                  role: "assistant",
                  id: "a",
                  sequence: 2,
                  content: answer,
                  run_id: rid,
                  status: "completed",
                  trace_id: trace,
                  result: { message_id: "a", result },
                  feedback: vote,
                },
              ]
            : [],
        },
      });
    return route.fulfill({
      json: method === "POST" ? body : deleted ? [] : [body],
    });
  });
  await page.goto("/chat");
  await page.getByRole("button", { name: "Start a conversation" }).click();
  await page.getByLabel("Message", { exact: true }).fill(query);
  await page.getByRole("button", { name: "Send", exact: true }).click();
  if (refresh) {
    await expect(page.getByRole("alert")).toBeVisible();
    expect(await page.evaluate(() => sessionStorage.getItem("support.turn.conversation"))).toBe(turnKey);
    await page.reload();
  } else await page.getByRole("button", { name: "Retry delivery" }).click();
  await expect(page.locator("article.user")).toHaveCount(1);
  await expect(page.locator("article.assistant footer")).toContainText(
    /First event .*First answer .*Delivery/,
  );
  await expect(page.locator(".compose")).not.toContainText("First event");
  await page.getByRole("button", { name: "[DOC:abc]", exact: true }).click();
  await expect(page.getByRole("dialog")).toContainText(source.quote);
  await page.keyboard.press("Escape");
  await page.getByRole("button", { name: "Feedback", exact: true }).click();
  await page.getByLabel("Correction reason").fill("Verified");
  await page.getByRole("button", { name: "Save feedback" }).click();
  await page.reload();
  await expect(
    page.getByRole("button", { name: "Edit feedback" }),
  ).toBeVisible();
  await page.getByText(/Workflow · answered/).click();
  await expect(page.locator("details")).toContainText("Trace trace");
  await page.getByRole("button", { name: "Actions for Job status" }).click();
  await page.getByRole("button", { name: "Delete", exact: true }).click();
  await page.getByRole("button", { name: "Delete permanently" }).click();
  await expect(page).toHaveURL(/\/chat$/);
  expect(submits).toBe(1);
  expect(deleted).toBe(true);
});
