// Every server-supplied string is attacker-influenced (it comes from what a user
// said to the assistant). The panel must show it as text and never as markup.
const { test, expect, standardData, summary, detail, turn, ADMIN } = require("./fixtures");

// Each payload would set window.__pwned, open a dialog or request a resource
// if it were ever parsed as HTML. The fixture also fails on any stray request.
const PAYLOADS = [
  `<img src=x onerror="window.__pwned='img'">`,
  `<script>window.__pwned='script'</script>`,
  `</pre><svg onload="window.__pwned='svg'"></svg>`,
  `<iframe srcdoc="<script>parent.__pwned='iframe'</script>"></iframe>`,
  `<a href="javascript:window.__pwned='a'" id="evil">x</a>`,
  `"><details open ontoggle="window.__pwned='details'">`,
  `<style>*{display:none}</style>`,
  `<img src="http://evil.test/exfil?c=1">`,
  `{{constructor.constructor('window.__pwned=1')()}} \${window.__pwned=1}`,
];

const EXPECTED_TAGS = new Set([
  "STYLE", "MAIN", "H1", "P", "SELECT", "OPTION", "BUTTON", "SECTION", "H2",
  "ARTICLE", "H3", "STRONG", "PRE", "DETAILS", "SUMMARY",
]);

async function shadowTags(panel) {
  return panel.page.evaluate(() => {
    const out = [];
    const visit = (el) => { out.push(el.tagName); [...el.children].forEach(visit); };
    [...document.querySelector("ai-plugin-history-panel").shadowRoot.children].forEach(visit);
    return out;
  });
}

async function expectInert(panel) {
  expect(await panel.page.evaluate(() => window.__pwned)).toBeUndefined();
  expect(panel.dialogs).toEqual([]);
  // Nothing but the panel's own tags exists in the shadow tree.
  const unexpected = (await shadowTags(panel)).filter((tag) => !EXPECTED_TAGS.has(tag));
  expect(unexpected).toEqual([]);
  // And no active content leaked into the light DOM either.
  expect(await panel.page.evaluate(() => document.querySelectorAll("img,iframe,svg,a,script:not([src])").length)).toBe(0);
}

test.describe("history panel treats server text as text", () => {
  for (const [i, payload] of PAYLOADS.entries()) {
    test(`transcript fields render literally (payload ${i})`, async ({ panel }) => {
      await panel.seed({
        entries: [{ entry_id: "one", title: payload }],
        groups: { one: [summary("a", { last_activity: payload, last_state: payload })] },
        details: {
          one: {
            a: detail("a", [turn({
              started: payload, state: payload, prompt: payload, partial: payload,
              final: payload, error: payload,
              events: [{ kind: payload, data: payload }], events_dropped: 0,
            })]),
          },
        },
      });
      await panel.mount(ADMIN);
      await panel.button(`${payload} · 1 turns · ${payload}`).click();
      // Shown verbatim: the same string appears as text in several places.
      await expect(panel.host.locator("pre").filter({ hasText: payload }).first()).toBeVisible();
      const text = await panel.text();
      expect(text.split(payload).length - 1).toBeGreaterThanOrEqual(6);
      await panel.host.locator("details").evaluate((d) => { d.open = true; });
      await expectInert(panel);
    });
  }

  test("a hostile integration title is an option label, not markup", async ({ panel }) => {
    const title = `</option></select><img src=x onerror="window.__pwned=1">`;
    await panel.seed({ ...standardData(), entries: [{ entry_id: "one", title }, { entry_id: "two", title: "Two" }] });
    await panel.mount(ADMIN);
    await expect(panel.host.getByRole("combobox", { name: "Integration" }).locator("option").first()).toHaveText(title);
    await expectInert(panel);
  });

  test("a hostile entry id and group id are only sent back as data", async ({ panel }) => {
    const id = `x"><img src=x onerror="window.__pwned=1">`;
    await panel.seed({
      entries: [{ entry_id: id, title: "Hostile" }],
      groups: { [id]: [summary(id)] },
      details: { [id]: { [id]: detail(id, [turn({ prompt: "ok" })]) } },
    });
    await panel.mount(ADMIN);
    await panel.button(`act-${id} · 1 turns · complete`).click();
    await expect(panel.host.getByText("ok", { exact: true })).toBeVisible();
    const get = (await panel.calls()).find((c) => c.type.endsWith("/get"));
    expect(get.message).toEqual({ type: "ai_plugin/history/get", entry_id: id, group_id: id });
    await expectInert(panel);
  });

  test("hostile language and user name values are not rendered as markup", async ({ panel }) => {
    await panel.seed(standardData());
    await panel.mount({ ...ADMIN, name: `<img src=x onerror="window.__pwned=1">` }, `de"><img src=x onerror="window.__pwned=1">`);
    await expect(panel.host.getByRole("heading", { level: 1 })).toBeVisible();
    await expectInert(panel);
  });

  test("a payload that tries to break out of <pre> via truncation marker text stays text", async ({ panel }) => {
    const payload = `</pre><h1>pwned heading</h1>`;
    await panel.seed({
      ...standardData(),
      details: { one: { a: detail("a", [turn({ prompt: payload, prompt_truncated: true })]) }, two: {} },
    });
    await panel.mount(ADMIN);
    await panel.button("act-a · 1 turns · complete").click();
    await expect(panel.host.locator("pre").first()).toHaveText(`${payload} … [truncated]`);
    await expect(panel.host.getByRole("heading", { name: "pwned heading" })).toHaveCount(0);
    await expectInert(panel);
  });

  test("a hostile transcript cannot reach the document outside the shadow root", async ({ panel }) => {
    await panel.seed({
      ...standardData(),
      details: { one: { a: detail("a", [turn({ prompt: `<h1 id="outside">outside</h1>` })]) }, two: {} },
    });
    await panel.mount(ADMIN);
    await panel.button("act-a · 1 turns · complete").click();
    await expect(panel.host.locator("pre").first()).toContainText("<h1");
    expect(await panel.page.locator("#outside").count()).toBe(0);
    expect(await panel.page.evaluate(() => document.body.querySelectorAll("h1").length)).toBe(0);
  });
});
