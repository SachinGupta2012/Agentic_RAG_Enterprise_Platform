import { test, expect } from "@playwright/test";

test.beforeEach(async ({ page }) => {
  await page.route("**/api/v1/*/health", (route) =>
    route.fulfill({
      json: { status: "ok", chunk_count: 47, document_count: 32 },
    }),
  );
});

test("open chat shows loading controls, then editable suggestions and a collapsible sidebar", async ({
  page,
}) => {
  await page.route("**/api/v1/conversations?**", (r) =>
    r.fulfill({ json: [] }),
  );
  let finish!: () => void;
  const waiting = new Promise<void>((r) => {
    finish = r;
  });
  await page.route("**/history?**", async (r) => {
    await waiting;
    await r.fulfill({
      json: {
        id: "a",
        messages: [],
        expires_at: new Date(Date.now() + 86400000).toISOString(),
      },
    });
  });
  await page.goto("/chat/a");
  await expect(
    page.getByRole("status").filter({ hasText: "Loading conversation" }),
  ).toBeVisible();
  await expect(
    page.getByRole("link", { name: "Search documents", exact: true }),
  ).toBeVisible();
  await page.getByRole("button", { name: "Dismiss loading tip" }).click();
  await expect(page.getByText("While your conversation loads")).toHaveCount(0);
  finish();
  await page.getByRole("button", { name: /How do I check a Job/ }).click();
  await expect(page.getByLabel("Message", { exact: true })).toHaveValue(
    /read its logs/,
  );
  await expect(page.getByLabel("Message", { exact: true })).toBeFocused();
  await page
    .getByRole("button", { name: "Close sidebar", exact: true })
    .click();
  await expect(page.locator("aside")).toBeHidden();
  await page.getByRole("button", { name: "Open sidebar", exact: true }).click();
  await expect(page.locator("aside")).toBeVisible();
});

test("search applies supported ticket filters, sorts real results and opens the historical reply", async ({
  page,
}) => {
  await page.route("**/api/v1/conversations?**", (r) =>
    r.fulfill({ json: [] }),
  );
  await page.route("**/retrieval/search", (r) => {
    expect(r.request().postDataJSON().filters).toEqual({
      priority: "high",
      department: "Support",
    });
    return r.fulfill({
      json: {
        latency_ms: 24,
        hits: [
          {
            ticket_id: "t2",
            subject: "Zebra",
            department: "Support",
            priority: "high",
            resolution_snippet: "A verified reply",
          },
          {
            ticket_id: "t1",
            subject: "Amber",
            department: "Support",
            priority: "high",
          },
        ],
      },
    });
  });
  await page.goto("/search/tickets");
  await expect(page.getByRole("heading", { name: "Ticket search" })).toBeVisible();
  await page.keyboard.press("Control+k");
  await expect(page.getByLabel("Search query")).toBeFocused();
  await page.getByRole("button", { name: "High", exact: true }).click();
  await page.getByRole("button", { name: "Search filters" }).click();
  await page.getByLabel("Department", { exact: true }).fill("Support");
  await page.getByLabel("Search query").fill("hardware");
  await page.getByRole("button", { name: "Apply filters" }).click();
  await expect(page.getByRole("status")).toContainText("2 results");
  await page
    .getByRole("columnheader", { name: "Ticket", exact: true })
    .getByRole("button")
    .click();
  await expect(page.locator("tbody tr").first()).toContainText("Amber");
  await page.getByRole("button", { name: /Zebra/ }).click();
  await expect(page.getByRole("dialog")).toContainText("A verified reply");
  await page.keyboard.press("Escape");
  await expect(
    page.getByRole("heading", { name: "Recently viewed" }),
  ).toBeVisible();
});

test("indexed file lookup sends only a filename scoped to the selected dataset", async ({
  page,
}) => {
  await page.route("**/api/v1/conversations?**", (r) =>
    r.fulfill({ json: [] }),
  );
  await page.route("**/documents/search", (r) => {
    expect(r.request().postDataJSON()).toEqual({
      query: "guide.pdf",
      filters: { dataset_type: "true_data", source: "true_data/guide.pdf" },
    });
    return r.fulfill({ json: { hits: [] } });
  });
  await page.goto("/search/documents");
  await page.getByRole("button", { name: "Reference documents" }).click();
  await page
    .getByLabel("Choose indexed file")
    .setInputFiles({
      name: "guide.pdf",
      mimeType: "application/pdf",
      buffer: Buffer.from("private file contents"),
    });
  await expect(page.getByText("No matching documents")).toBeVisible();
});

test("sidebar actions target the selected row without switching the open chat", async ({
  page,
}) => {
  await page.setViewportSize({ width: 390, height: 850 });
  const now = new Date().toISOString();
  const conversations = ["First chat", "Second chat"].map((title, index) => ({
    title,
    id: String(index),
    created_at: now,
    expires_at: new Date(Date.now() + 86400000).toISOString(),
  }));
  await page.route("**/api/v1/conversations**", (route) => {
    const path = new URL(route.request().url()).pathname;
    if (path.endsWith("/history"))
      return route.fulfill({ json: { ...conversations[0], messages: [] } });
    if (route.request().method() === "PATCH") {
      expect(path).toMatch(/\/1$/);
      conversations[1].title = route.request().postDataJSON().title;
      return route.fulfill({ json: { saved: true } });
    }
    if (route.request().method() === "DELETE") {
      expect(path).toMatch(/\/1$/);
      conversations.pop();
      return route.fulfill({ status: 204 });
    }
    return route.fulfill({ json: conversations });
  });
  await page.goto("/chat/0");
  await expect(page.locator(".chathead")).toContainText("First chat");
  await expect(page.locator(".chathead button")).toHaveCount(0);
  await page.getByLabel("Toggle navigation").click();
  const trigger = page.getByRole("button", { name: "Actions for Second chat" });
  await trigger.press("Enter");
  await page.keyboard.press("Escape");
  await expect(trigger).toBeFocused();
  await trigger.click();
  await page.getByRole("button", { name: "Rename", exact: true }).click();
  await page.getByLabel("Conversation title").fill("Renamed chat");
  await page.getByRole("button", { name: "Save title" }).click();
  await page.getByRole("button", { name: "Actions for Renamed chat" }).click();
  await page.getByRole("button", { name: "Delete", exact: true }).click();
  await expect(page.getByRole("dialog")).toContainText("Renamed chat");
  await page.getByRole("button", { name: "Delete permanently" }).click();
  await expect(page.getByRole("link", { name: "Renamed chat" })).toHaveCount(0);
  await expect(page).toHaveURL(/\/chat\/0$/);
});
for (const width of [390, 1280])
  test("find evidence at width " + width, async ({ page }) => {
    await page.setViewportSize({ width, height: 850 });
    await page.route("**/api/v1/conversations?**", (r) =>
      r.fulfill({ json: [] }),
    );
    await page.route("**/api/v1/documents/search", (r) =>
      r.fulfill({
        json: {
          hits: [
            {
              title: "Scheduling",
              section: "Job status",
              source: "Guide",
              snippet: "Synthetic text",
            },
          ],
        },
      }),
    );
    await page.goto("/chat");
    await page.getByRole("link", { name: "Explore documents" }).click();
    await page.getByLabel("Search query").fill("job status");
    await page.getByRole("button", { name: "Search", exact: true }).click();
    await page.getByRole("button", { name: /Scheduling/ }).click();
    await expect(page.getByRole("dialog")).toContainText("Job status");
    await page.keyboard.press("Escape");
    await expect(page.getByRole("dialog")).toHaveCount(0);
  });
