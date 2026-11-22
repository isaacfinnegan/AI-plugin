const { test, expect, standardData, MEMBER, SECRET } = require("./fixtures");

const DENIED = "Administrator access required.";

test.describe("history panel without administrator rights", () => {
  test.beforeEach(async ({ panel }) => {
    await panel.seed(standardData());
  });

  test("shows only the denial and makes no WebSocket call", async ({ panel }) => {
    await panel.mount(MEMBER);
    await expect(panel.host.getByText(DENIED)).toBeVisible();
    await expect(panel.host.getByRole("heading", { level: 1 })).toHaveText("Assist history");
    await expect(panel.host.getByRole("button")).toHaveCount(0);
    await expect(panel.host.getByRole("combobox")).toHaveCount(0);
    expect(await panel.calls()).toEqual([]);
    const text = await panel.text();
    expect(text).not.toContain(SECRET);
    expect(text).not.toContain("One");
    expect(text).not.toContain("act-a");
  });

  test("denial is localised", async ({ panel }) => {
    await panel.mount(MEMBER, "de");
    await expect(panel.host.getByText("Administratorzugriff erforderlich.")).toBeVisible();
    expect(await panel.calls()).toEqual([]);
  });

  // KNOWN PRODUCTION DEFECT (not fixed here: this task may not change
  // production code). history-panel.js `set hass` gates loading on
  // `is_admin === true`, but render() (line ~120) gates the admin UI on
  // truthiness, so a truthy non-boolean is_admin renders the admin chrome
  // (selector, Refresh, Clear) instead of the denial. No data is loaded and the
  // server enforces admin, so nothing leaks; the two gates merely disagree.
  for (const [label, user] of [
    ["no user object", undefined],
    ["user without is_admin", { id: "x" }],
    ["is_admin as the string 'true'", { id: "x", is_admin: "true" }],
    ["is_admin as 1", { id: "x", is_admin: 1 }],
    ["is_admin null", { id: "x", is_admin: null }],
  ]) {
    test(`strictly requires is_admin === true: ${label}`, async ({ panel }) => {
      await panel.mount(user);
      await expect(panel.host.getByText(DENIED)).toBeVisible();
      expect(await panel.calls()).toEqual([]);
      expect(await panel.text()).not.toContain("act-a");
    });
  }

  for (const user of [{ id: "x", is_admin: "true" }, { id: "x", is_admin: 1 }]) {
    test(`truthy non-boolean is_admin (${JSON.stringify(user.is_admin)}) loads no data at all`, async ({ panel }) => {
      await panel.mount(user);
      await expect(panel.host).toBeAttached();
      expect(await panel.calls()).toEqual([]);
      const text = await panel.text();
      expect(text).not.toContain(SECRET);
      expect(text).not.toContain("act-a");
    });
  }

  test("the panel never even asks the server as a member, even when re-rendered", async ({ panel }) => {
    await panel.mount(MEMBER);
    await panel.page.evaluate(() => document.querySelector("ai-plugin-history-panel").render());
    await panel.page.evaluate(() => document.querySelector("ai-plugin-history-panel").connectedCallback());
    expect(await panel.calls()).toEqual([]);
  });

  test("a non-admin cannot reach transcript state through reconnect", async ({ panel }) => {
    await panel.mount(MEMBER);
    await panel.page.evaluate(() => {
      const el = document.querySelector("ai-plugin-history-panel");
      el.remove();
      document.body.appendChild(el);
    });
    await expect(panel.host.getByText(DENIED)).toBeVisible();
    expect(await panel.calls()).toEqual([]);
  });
});
