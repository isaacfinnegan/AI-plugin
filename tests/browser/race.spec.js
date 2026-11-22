// Clear / refresh / selection races. Responses are held in the fake and released
// out of order; the assertions are on what the user can SEE, plus the exact call
// sequence, so a stale response that resurrects data fails visibly.
const { test, expect, standardData, summary, detail, turn, ADMIN, SECRET } = require("./fixtures");

const A = "act-a · 1 turns · complete";

// A stale answer may only mutate state without rendering; any later interaction
// re-renders, so force one and check what the user would see next.
const rerender = (panel) =>
  panel.page.evaluate(() => document.querySelector("ai-plugin-history-panel").render());

test.describe("history panel races", () => {
  test.beforeEach(async ({ panel }) => {
    await panel.seed(standardData());
  });

  async function openTranscript(panel) {
    await panel.mount(ADMIN);
    await panel.button(A).click();
    await expect(panel.host.getByText(SECRET)).toBeVisible();
  }

  test("a refresh answered after clear started cannot resurrect cleared data", async ({ panel }) => {
    await openTranscript(panel);
    await panel.hold("list");
    await panel.hold("clear");
    await panel.button("Refresh").click();
    const [, , refreshList] = await panel.waitCalls("list", 3);
    await panel.button("Clear history").click();
    const [clear] = await panel.waitCalls("clear", 1);
    // Clearing hides the transcript and conversation list immediately.
    await expect(panel.host.getByText("No conversations.")).toBeVisible();
    expect(await panel.text()).not.toContain(SECRET);

    // The stale refresh was computed BEFORE the clear took effect (still has "a").
    await panel.release(refreshList);
    await expect(panel.button(A)).toHaveCount(0);
    expect(await panel.text()).not.toContain(SECRET);

    await panel.release(clear);
    // After the clear lands the panel reloads; let that list through.
    await panel.unhold("list");
    const lists = await panel.waitCalls("list", 4);
    await panel.release(lists.at(-1));
    await expect(panel.host.getByText("No conversations.")).toBeVisible();
    await expect(panel.button(A)).toHaveCount(0);
    expect(await panel.text()).not.toContain(SECRET);
  });

  test("a refresh started after clear began cannot show data from before the clear", async ({ panel }) => {
    await openTranscript(panel);
    await panel.hold("list");
    await panel.hold("clear");
    await panel.button("Clear history").click();
    const [clear] = await panel.waitCalls("clear", 1);
    await panel.button("Refresh").click();
    const lists = await panel.waitCalls("list", 3);
    const staleRefresh = lists.at(-1); // answered with pre-clear data (clear is held)
    await panel.release(clear);        // server clears now
    await panel.release(staleRefresh); // the stale answer arrives after
    await expect(panel.button(A)).toHaveCount(0);
    expect(await panel.text()).not.toContain(SECRET);
    // The reload that follows the clear shows the real (empty) state.
    await panel.unhold("list");
    const all = await panel.waitCalls("list", 4);
    await panel.release(all.at(-1));
    await expect(panel.host.getByText("No conversations.")).toBeVisible();
  });

  test("a transcript response that lands after clear never shows", async ({ panel }) => {
    await panel.mount(ADMIN);
    await panel.hold("get");
    await panel.hold("clear");
    await panel.button(A).click();
    const [get] = await panel.waitCalls("get", 1);
    await panel.button("Clear history").click();
    const [clear] = await panel.waitCalls("clear", 1);
    await panel.release(get);
    await rerender(panel);
    await expect(panel.host.getByText(SECRET)).toHaveCount(0);
    await panel.release(clear);
    await panel.unhold("get");
    await expect(panel.host.getByText("No conversations.")).toBeVisible();
    expect(await panel.text()).not.toContain(SECRET);
  });

  test("responses arriving in reverse order: the latest request wins", async ({ panel }) => {
    await panel.mount(ADMIN);
    await panel.hold("list");
    await panel.button("Refresh").click();
    await panel.seed({ groups: { one: [summary("a"), summary("n", { last_activity: "act-new" })] } });
    await panel.button("Refresh").click();
    const lists = await panel.waitCalls("list", 4);
    const [first, second] = lists.slice(-2);
    await panel.release(second); // newest answer first
    await expect(panel.button("act-new · 1 turns · complete")).toBeVisible();
    await panel.release(first);  // older answer must not overwrite
    await expect(panel.button("act-new · 1 turns · complete")).toBeVisible();
  });

  test("switching integration discards a pending transcript from the previous one", async ({ panel }) => {
    await panel.mount(ADMIN);
    await panel.hold("get");
    await panel.button(A).click();
    const [get] = await panel.waitCalls("get", 1);
    await panel.host.getByRole("combobox", { name: "Integration" }).selectOption("two");
    await expect(panel.button("act-b · 1 turns · complete")).toBeVisible();
    await panel.release(get);
    await rerender(panel);
    await expect(panel.host.getByText(SECRET)).toHaveCount(0);
    expect(await panel.text()).not.toContain(SECRET);
    await expect(panel.host.getByRole("combobox", { name: "Integration" })).toHaveValue("two");
  });

  test("a transcript opened after switching is for the new integration only", async ({ panel }) => {
    await panel.mount(ADMIN);
    await panel.host.getByRole("combobox", { name: "Integration" }).selectOption("two");
    await panel.button("act-b · 1 turns · complete").click();
    await expect(panel.host.getByText("prompt-b")).toBeVisible();
    const get = (await panel.calls()).filter((c) => c.type.endsWith("/get")).at(-1);
    expect(get.message.entry_id).toBe("two");
    expect(await panel.text()).not.toContain(SECRET);
  });

  test("a conversation whose transcript vanishes mid-open falls back to a fresh list", async ({ panel }) => {
    await panel.mount(ADMIN);
    await panel.seed({ details: { one: {} } }); // get -> not_found
    await panel.button(A).click();
    await expect.poll(async () => (await panel.commands()).slice(-1)[0]).toBe("list");
    expect(await panel.text()).not.toContain(SECRET);
  });

  test("unmounting while requests are pending ignores their late answers", async ({ panel }) => {
    await panel.mount(ADMIN);
    await panel.hold("list");
    await panel.hold("get");
    await panel.page.evaluate(() => { window.detached = document.querySelector("ai-plugin-history-panel"); });
    await panel.button("Refresh").click();
    const lists = await panel.waitCalls("list", 3);
    await panel.page.evaluate(() => window.detached.remove());
    // A stale refresh answered after unmount, and a transcript request issued
    // from the still-referenced element, must not repopulate the detached panel.
    await panel.release(lists.at(-1));
    const rendered = () => panel.page.evaluate(() => window.detached.shadowRoot.textContent);
    await expect.poll(rendered).not.toContain("act-a");
    expect(await rendered()).not.toContain(SECRET);
    expect(await panel.page.evaluate(() => [window.detached.group, window.detached.groups.length]))
      .toEqual([null, 0]);
  });

  test("rapid double clear issues two clears but ends empty", async ({ panel }) => {
    await openTranscript(panel);
    await panel.hold("clear");
    await panel.button("Clear history").click();
    await panel.button("Clear history").click();
    const clears = await panel.waitCalls("clear", 2);
    for (const index of clears) await panel.release(index);
    await panel.unhold("clear");
    await expect(panel.host.getByText("No conversations.")).toBeVisible();
    expect(await panel.text()).not.toContain(SECRET);
  });

  test("refresh while a different transcript is newer shows the newest turns", async ({ panel }) => {
    await openTranscript(panel);
    await panel.seed({
      details: { one: { a: detail("a", [turn({ prompt: SECRET }), turn({ prompt: "second-turn", final: "r2" })]) } },
    });
    await panel.button("Refresh").click();
    await expect(panel.host.getByText("second-turn")).toBeVisible();
  });
});
