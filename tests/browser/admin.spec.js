const { test, expect, standardData, ADMIN, SECRET } = require("./fixtures");

test.describe("history panel as administrator", () => {
  test.beforeEach(async ({ panel }) => {
    await panel.seed(standardData());
  });

  test("loads integrations, conversations and a transcript", async ({ panel }) => {
    await panel.mount(ADMIN);
    await expect(panel.host.getByRole("heading", { name: "Assist history", level: 1 })).toBeVisible();
    const select = panel.host.getByRole("combobox", { name: "Integration" });
    await expect(select.locator("option")).toHaveText(["One", "Two"]);
    await expect(select).toHaveValue("one");
    await expect(panel.button("act-a · 1 turns · complete")).toBeVisible();
    // Initial load: unscoped list, then the first entry's own list.
    expect(await panel.commands()).toEqual(["list", "list"]);
    expect((await panel.calls())[0].message).toEqual({ type: "ai_plugin/history/list" });
    expect((await panel.calls())[1].message).toEqual({ type: "ai_plugin/history/list", entry_id: "one" });

    await panel.button("act-a · 1 turns · complete").click();
    await expect(panel.host.getByText(SECRET)).toBeVisible();
    await expect(panel.host.getByText("reply-a")).toBeVisible();
    const get = (await panel.calls()).find((c) => c.type.endsWith("/get"));
    expect(get.message).toEqual({ type: "ai_plugin/history/get", entry_id: "one", group_id: "a" });
  });

  test("switching integration drops the open transcript and scopes the next calls", async ({ panel }) => {
    await panel.mount(ADMIN);
    await panel.button("act-a · 1 turns · complete").click();
    await expect(panel.host.getByText(SECRET)).toBeVisible();

    await panel.host.getByRole("combobox", { name: "Integration" }).selectOption("two");
    await expect(panel.button("act-b · 1 turns · complete")).toBeVisible();
    await expect(panel.host.getByText(SECRET)).toHaveCount(0);
    expect(await panel.text()).not.toContain(SECRET);
    const last = (await panel.calls()).at(-1);
    expect(last.message).toEqual({ type: "ai_plugin/history/list", entry_id: "two" });
  });

  test("refresh keeps the open conversation and shows new data", async ({ panel }) => {
    await panel.mount(ADMIN);
    await panel.button("act-a · 1 turns · complete").click();
    await expect(panel.host.getByText("reply-a")).toBeVisible();
    await panel.seed({
      details: { one: { a: { group_id: "a", turns: [{ ...standardData().details.one.a.turns[0], final: "reply-a-v2" }] } } },
    });
    await panel.button("Refresh").click();
    await expect(panel.host.getByText("reply-a-v2")).toBeVisible();
    await expect(panel.host.getByText("reply-a", { exact: true })).toHaveCount(0);
  });

  test("refresh closes a conversation that no longer exists", async ({ panel }) => {
    await panel.mount(ADMIN);
    await panel.button("act-a · 1 turns · complete").click();
    await expect(panel.host.getByText(SECRET)).toBeVisible();
    await panel.seed({ groups: { one: [], two: [] }, details: { one: {}, two: {} } });
    await panel.button("Refresh").click();
    await expect(panel.host.getByText("No conversations.")).toBeVisible();
    expect(await panel.text()).not.toContain(SECRET);
  });

  test("clear asks for confirmation, calls clear for the selected entry only, then reloads", async ({ panel }) => {
    await panel.mount(ADMIN);
    await panel.button("act-a · 1 turns · complete").click();
    await expect(panel.host.getByText(SECRET)).toBeVisible();

    await panel.button("Clear history").click();
    await expect(panel.host.getByText("No conversations.")).toBeVisible();
    expect(panel.dialogs).toEqual(["Clear recent Assist history for this integration? This cannot be undone."]);
    expect(await panel.text()).not.toContain(SECRET);
    const clears = (await panel.calls()).filter((c) => c.type.endsWith("/clear"));
    expect(clears.map((c) => c.message)).toEqual([{ type: "ai_plugin/history/clear", entry_id: "one" }]);
    expect((await panel.calls()).at(-1).message).toEqual({ type: "ai_plugin/history/list", entry_id: "one" });
    // The other integration is untouched.
    await panel.host.getByRole("combobox", { name: "Integration" }).selectOption("two");
    await expect(panel.button("act-b · 1 turns · complete")).toBeVisible();
  });

  test("declining the confirmation does nothing and keeps the transcript", async ({ panel }) => {
    panel.mode.accept = false;
    await panel.mount(ADMIN);
    await panel.button("act-a · 1 turns · complete").click();
    await expect(panel.host.getByText(SECRET)).toBeVisible();
    const before = (await panel.calls()).length;
    await panel.button("Clear history").click();
    await expect.poll(() => panel.dialogs.length).toBe(1);
    expect((await panel.calls()).length).toBe(before);
    await expect(panel.host.getByText(SECRET)).toBeVisible();
  });

  test("a failed clear reports the error and calls nothing else", async ({ panel }) => {
    await panel.mount(ADMIN);
    await panel.hold("clear");
    await panel.button("Clear history").click();
    const [index] = await panel.waitCalls("clear", 1);
    const before = (await panel.calls()).length;
    await panel.fail(index, "home_assistant_error");
    await expect(panel.host.getByText("Unable to clear history.")).toBeVisible();
    expect((await panel.calls()).length).toBe(before);
  });

  test("a list failure shows an error and no stale transcript", async ({ panel }) => {
    await panel.mount(ADMIN);
    await panel.button("act-a · 1 turns · complete").click();
    await expect(panel.host.getByText(SECRET)).toBeVisible();
    await panel.hold("list");
    await panel.button("Refresh").click();
    const indexes = await panel.waitCalls("list", 3);
    await panel.fail(indexes.at(-1), "unknown_error");
    await expect(panel.host.getByText("Unable to load history.")).toBeVisible();
    expect(await panel.text()).not.toContain(SECRET);
  });

  test("an integration that unloads falls back to the remaining one", async ({ panel }) => {
    await panel.mount(ADMIN);
    await panel.button("act-a · 1 turns · complete").click();
    await expect(panel.host.getByText(SECRET)).toBeVisible();
    await panel.seed({
      entries: [{ entry_id: "two", title: "Two" }],
      groups: { two: standardData().groups.two },
      details: { two: standardData().details.two },
    });
    await panel.button("Refresh").click();
    await expect(panel.button("act-b · 1 turns · complete")).toBeVisible();
    await expect(panel.host.getByRole("combobox", { name: "Integration" })).toHaveValue("two");
    expect(await panel.text()).not.toContain(SECRET);
  });

  test("German UI strings", async ({ panel }) => {
    await panel.mount(ADMIN, "de");
    await expect(panel.host.getByRole("heading", { name: "Assist-Verlauf" })).toBeVisible();
    await expect(panel.button("Aktualisieren")).toBeVisible();
    await expect(panel.button("Verlauf löschen")).toBeVisible();
  });

  test("a routine hass update for the same admin does not reload or reset", async ({ panel }) => {
    await panel.mount(ADMIN);
    await panel.button("act-a · 1 turns · complete").click();
    await expect(panel.host.getByText(SECRET)).toBeVisible();
    const before = (await panel.calls()).length;
    await panel.setHass({ ...ADMIN });
    await panel.setHass({ ...ADMIN, name: "Renamed" });
    expect((await panel.calls()).length).toBe(before);
    await expect(panel.host.getByText(SECRET)).toBeVisible();
  });

  test("never persists transcripts in browser storage", async ({ panel }) => {
    await panel.mount(ADMIN);
    await panel.button("act-a · 1 turns · complete").click();
    await expect(panel.host.getByText(SECRET)).toBeVisible();
    const stored = await panel.page.evaluate(async () => ({
      local: JSON.stringify({ ...localStorage }),
      session: JSON.stringify({ ...sessionStorage }),
      cookie: document.cookie,
      databases: (indexedDB.databases ? await indexedDB.databases() : []).length,
      // The Cache API only exists in secure contexts; the fake origin is plain http.
      caches: typeof caches === "undefined" ? 0 : (await caches.keys()).length,
    }));
    expect(stored).toEqual({ local: "{}", session: "{}", cookie: "", databases: 0, caches: 0 });
  });
});
