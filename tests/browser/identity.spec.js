// Identity switches on a live panel: HA hands the same element a new `hass`
// when the user logs out/in or loses admin. Sensitive state must vanish in the
// same task as the assignment, before any request can complete.
const { test, expect, standardData, ADMIN, OTHER_ADMIN, MEMBER, SECRET } = require("./fixtures");

const A = "act-a · 1 turns · complete";
const DENIED = "Administrator access required.";

async function openTranscript(panel, user = ADMIN) {
  await panel.mount(user);
  await panel.button(A).click();
  await expect(panel.host.getByText(SECRET)).toBeVisible();
}

test.describe("history panel identity switches", () => {
  test.beforeEach(async ({ panel }) => {
    await panel.seed(standardData());
  });

  test("losing admin wipes the transcript synchronously, in the same task", async ({ panel }) => {
    await openTranscript(panel);
    const snapshot = await panel.page.evaluate(([user, lang]) => {
      // No await between the swap and the reads: nothing async can interleave.
      window.setHass(user, lang);
      const el = document.querySelector("ai-plugin-history-panel");
      return {
        text: window.panelText(),
        group: el.group, groups: el.groups.length, entries: el.entries.length, entry: el.entry,
      };
    }, [MEMBER, "en"]);
    expect(snapshot.text).toContain(DENIED);
    expect(snapshot.text).not.toContain(SECRET);
    expect(snapshot.text).not.toContain("act-a");
    expect(snapshot).toMatchObject({ group: null, groups: 0, entries: 0, entry: "" });
    await expect(panel.host.getByRole("button")).toHaveCount(0);
  });

  test("late answers requested as admin never reach a member's screen", async ({ panel }) => {
    await openTranscript(panel);
    await panel.hold("get");
    await panel.button(A).click(); // single in-flight request: its token === this.request
    const [get] = (await panel.waitCalls("get", 2)).slice(-1);
    const before = (await panel.calls()).length;

    await panel.setHass(MEMBER);
    await expect(panel.host.getByText(DENIED)).toBeVisible();
    await panel.release(get);
    await panel.page.evaluate(() => new Promise((r) => setTimeout(r, 100)));

    expect(await panel.text()).not.toContain(SECRET);
    expect(await panel.text()).not.toContain("act-a");
    expect(await panel.text()).toContain(DENIED);
    // Even though render() stops early for a non-admin, the transcript must not
    // sit on the element in memory either.
    expect(await panel.page.evaluate(() => {
      const el = document.querySelector("ai-plugin-history-panel");
      return [el.group, el.groups.length];
    })).toEqual([null, 0]);
    expect((await panel.calls()).length).toBe(before); // member made no calls
  });

  test("admin to another admin: old data gone at once, new identity loads from scratch", async ({ panel }) => {
    await openTranscript(panel);
    await panel.hold("list");
    const text = await panel.page.evaluate(([user]) => {
      window.setHass(user, "en");
      return window.panelText();
    }, [OTHER_ADMIN]);
    expect(text).not.toContain(SECRET);
    expect(text).not.toContain("act-a");
    // The new identity starts with an unscoped list (no leaked entry selection).
    const calls = await panel.calls();
    const first = calls.at(-1);
    expect(first.user).toBe(OTHER_ADMIN.id);
    expect(first.message).toEqual({ type: "ai_plugin/history/list" });
    await expect(panel.host.getByText("No conversations.")).toBeVisible();

    await panel.unhold("list"); // the follow-up scoped list now answers at once
    await panel.release(first.index);
    await expect(panel.button(A)).toBeVisible();
    const scoped = (await panel.calls()).at(-1);
    expect(scoped.message).toEqual({ type: "ai_plugin/history/list", entry_id: "one" });
    expect(scoped.user).toBe(OTHER_ADMIN.id);
    // The transcript must be requested again; it is not carried over.
    expect(await panel.text()).not.toContain(SECRET);
  });

  test("a response to the previous admin's request is dropped after the switch", async ({ panel }) => {
    await openTranscript(panel);
    await panel.hold("get");
    await panel.button("Refresh").click();
    const [get] = await panel.waitCalls("get", 2).then((i) => i.slice(-1));
    await panel.setHass(OTHER_ADMIN);
    await panel.release(get);
    await panel.page.evaluate(() => new Promise((r) => setTimeout(r, 100)));
    expect(await panel.text()).not.toContain(SECRET);
  });

  test("a clear confirmed by the previous identity cannot trigger a reload for the new one", async ({ panel }) => {
    await panel.mount(ADMIN);
    await panel.hold("clear");
    await panel.button("Clear history").click();
    const [clear] = await panel.waitCalls("clear", 1);
    await panel.setHass(OTHER_ADMIN);
    await expect(panel.button(A).or(panel.host.getByText("No conversations."))).toBeVisible();
    const before = (await panel.calls()).length;
    await panel.release(clear);
    await panel.page.evaluate(() => new Promise((r) => setTimeout(r, 150)));
    expect((await panel.calls()).length).toBe(before);
  });

  test("a failed clear from the previous identity shows no error for the new one", async ({ panel }) => {
    await panel.mount(ADMIN);
    await panel.hold("clear");
    await panel.button("Clear history").click();
    const [clear] = await panel.waitCalls("clear", 1);
    await panel.setHass(OTHER_ADMIN);
    await panel.fail(clear, "home_assistant_error");
    await panel.page.evaluate(() => new Promise((r) => setTimeout(r, 150)));
    expect(await panel.text()).not.toContain("Unable to clear history.");
  });

  test("regaining admin starts fresh and shows data again", async ({ panel }) => {
    await panel.mount(MEMBER);
    await expect(panel.host.getByText(DENIED)).toBeVisible();
    expect(await panel.calls()).toEqual([]);
    await panel.setHass(ADMIN);
    await expect(panel.button(A)).toBeVisible();
    await expect(panel.host.getByText(DENIED)).toHaveCount(0);
  });

  test("admin -> member -> admin never carries the old transcript back", async ({ panel }) => {
    await openTranscript(panel);
    await panel.setHass(MEMBER);
    await expect(panel.host.getByText(DENIED)).toBeVisible();
    await panel.setHass(ADMIN);
    await expect(panel.button(A)).toBeVisible();
    // Conversation list is back, transcript is closed until re-opened.
    expect(await panel.text()).not.toContain(SECRET);
  });

  test("same user id with a changed admin flag is treated as a new identity", async ({ panel }) => {
    await openTranscript(panel, { id: "same", is_admin: true });
    await panel.setHass({ id: "same", is_admin: false });
    await expect(panel.host.getByText(DENIED)).toBeVisible();
    expect(await panel.text()).not.toContain(SECRET);
  });

  test("a different user id with the same flag is treated as a new identity", async ({ panel }) => {
    await openTranscript(panel, { id: "u1", is_admin: true });
    const text = await panel.page.evaluate(() => {
      window.setHass({ id: "u2", is_admin: true }, "en");
      return window.panelText();
    });
    expect(text).not.toContain(SECRET);
  });

  test("the transcript is not left in the DOM of a panel that was disconnected", async ({ panel }) => {
    await openTranscript(panel);
    const text = await panel.page.evaluate(() => {
      const el = document.querySelector("ai-plugin-history-panel");
      el.remove();
      return el.shadowRoot.textContent;
    });
    expect(text).not.toContain(SECRET);
  });
});
