import { test, expect } from "@playwright/test";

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
