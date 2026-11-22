// Shared Playwright fixture for the history panel browser tests.
//
// The page is served from a fake origin through page.route(): "/" is a
// minimal HTML shell and "/history-panel.js" is the REAL production file,
// read from disk at test time (never a copy). Any other request is recorded
// as a problem and fails the test, which also catches injected markup that
// tries to load a resource.
//
// Home Assistant is replaced by an in-page fake. `hass.callWS` records every
// call and computes the server's answer at *call* time (as a real server
// would), but a test can hold responses of one command type and later release
// or fail them in any order to force races deterministically.
const fs = require("node:fs");
const path = require("node:path");
const base = require("@playwright/test");

const ORIGIN = "http://ha.test";
// HISTORY_PANEL_JS lets mutation checks point the suite at a modified copy;
// by default the real production file is used.
const PANEL_FILE = path.resolve(
  process.env.HISTORY_PANEL_JS
    || path.join(__dirname, "../../custom_components/ai_plugin/frontend/history-panel.js")
);
const HTML = `<!doctype html><html><head><meta charset="utf-8"><title>panel</title></head>
<body><script src="/history-panel.js"></script></body></html>`;

// Runs in the page before any script (serialised, so it must be self-contained).
function installFake() {
  const clone = (v) => JSON.parse(JSON.stringify(v));
  const codeError = (code) => Object.assign(new Error(code), { code });
  const fake = {
    calls: [], // { index, type, message, user, state: pending | resolved | rejected }
    holds: new Set(),
    pending: new Map(), // index -> { resolve, reject, outcome }
    data: { entries: [], groups: {}, details: {} },
  };

  function serve(message, user) {
    if (!user || user.is_admin !== true) throw codeError("unauthorized");
    const d = fake.data;
    const command = message.type.split("/").pop();
    if (command === "list") {
      const out = { entries: clone(d.entries) };
      if (message.entry_id !== undefined) {
        if (!(message.entry_id in d.groups)) throw codeError("not_found");
        out.entry_id = message.entry_id;
        out.groups = clone(d.groups[message.entry_id]);
      }
      return out;
    }
    if (command === "get") {
      const g = (d.details[message.entry_id] || {})[message.group_id];
      if (!g) throw codeError("not_found");
      return { entry_id: message.entry_id, group: clone(g) };
    }
    if (command === "clear") {
      if (!(message.entry_id in d.groups)) throw codeError("not_found");
      // The effect lands when the response is delivered, so a held clear
      // leaves data in place and reads issued meanwhile see the old state.
      return {
        commit() { d.groups[message.entry_id] = []; d.details[message.entry_id] = {}; },
        value: { cleared: true },
      };
    }
    throw codeError("unknown_command");
  }

  fake.hassFor = (user, language = "en") => ({
    user,
    language,
    callWS(message) {
      const index = fake.calls.length;
      const record = {
        index, type: message.type, message: clone(message),
        user: user ? user.id : null, state: "pending",
      };
      fake.calls.push(record);
      let outcome;
      try {
        const served = serve(message, user);
        outcome = served && served.commit ? served : { value: served };
      } catch (error) { outcome = { error }; }
      return new Promise((resolve, reject) => {
        const settle = (o) => {
          record.state = o.error ? "rejected" : "resolved";
          if (o.error) return reject(o.error);
          if (o.commit) o.commit();
          return resolve(o.value);
        };
        if (fake.holds.has(message.type.split("/").pop())) {
          fake.pending.set(index, { settle, outcome });
        } else {
          settle(outcome);
        }
      });
    },
  });
  fake.release = (index) => {
    const p = fake.pending.get(index);
    fake.pending.delete(index);
    p.settle(p.outcome);
  };
  fake.fail = (index, code) => {
    const p = fake.pending.get(index);
    fake.pending.delete(index);
    p.settle({ error: codeError(code) });
  };
  window.fake = fake;

  // Rendered text of the panel's shadow DOM (textContent only, no <style>).
  window.panelText = () => {
    const host = document.querySelector("ai-plugin-history-panel");
    const out = [];
    const visit = (el) => {
      if (el.tagName === "STYLE") return;
      for (const n of el.childNodes) {
        if (n.nodeType === 3) out.push(n.textContent);
        else visit(n);
      }
    };
    if (host) visit(host.shadowRoot);
    return out.join("\n");
  };
  window.mountPanel = (user, language) => {
    const el = document.createElement("ai-plugin-history-panel");
    el.hass = fake.hassFor(user, language);
    document.body.appendChild(el);
  };
  // Like HA: a new hass object arrives on the existing element.
  window.setHass = (user, language) => {
    document.querySelector("ai-plugin-history-panel").hass = fake.hassFor(user, language);
  };
}

const summary = (id, over = {}) => ({
  group_id: id, last_activity: `act-${id}`, turn_count: 1, last_state: "complete", ...over,
});
const turn = (over = {}) => ({
  started: "t0", state: "complete", elapsed_ms: 12, prompt: "prompt", partial: "",
  final: "final", events: [], events_dropped: 0, error: null,
  prompt_truncated: false, partial_truncated: false, final_truncated: false, ...over,
});
const detail = (id, turns) => ({ group_id: id, turns: turns || [turn()] });

const ADMIN = { id: "admin-1", name: "Admin", is_admin: true };
const OTHER_ADMIN = { id: "admin-2", name: "Admin Two", is_admin: true };
const MEMBER = { id: "member-1", name: "Member", is_admin: false };

// Two integrations; "one" holds a conversation "a" with a secret transcript.
const SECRET = "SECRET-TRANSCRIPT-ONE";
function standardData() {
  return {
    entries: [{ entry_id: "one", title: "One" }, { entry_id: "two", title: "Two" }],
    groups: { one: [summary("a")], two: [summary("b")] },
    details: {
      one: { a: detail("a", [turn({ prompt: SECRET, final: "reply-a" })]) },
      two: { b: detail("b", [turn({ prompt: "prompt-b", final: "reply-b" })]) },
    },
  };
}

const test = base.test.extend({
  panel: async ({ page }, use) => {
    const problems = [];
    const dialogs = [];
    const mode = { accept: true };
    page.on("pageerror", (e) => problems.push(`pageerror: ${e.message}`));
    page.on("console", (m) => { if (m.type() === "error") problems.push(`console.error: ${m.text()}`); });
    page.on("dialog", (d) => { dialogs.push(d.message()); return mode.accept ? d.accept() : d.dismiss(); });
    await page.route(`${ORIGIN}/**`, (route) => {
      const url = new URL(route.request().url());
      if (url.pathname === "/") return route.fulfill({ contentType: "text/html", body: HTML });
      if (url.pathname === "/history-panel.js") {
        return route.fulfill({ contentType: "text/javascript", body: fs.readFileSync(PANEL_FILE, "utf8") });
      }
      problems.push(`unexpected request: ${url.pathname}`);
      return route.fulfill({ status: 404, body: "" });
    });
    await page.route((u) => u.origin !== ORIGIN, (route) => {
      problems.push(`external request: ${route.request().url()}`);
      return route.abort();
    });
    await page.addInitScript(installFake);
    await page.goto(`${ORIGIN}/`);

    const host = page.locator("ai-plugin-history-panel");
    const api = {
      page, host, dialogs, mode, problems,
      seed: (data) => page.evaluate((d) => { Object.assign(window.fake.data, d); }, data),
      mount: (user, language) => page.evaluate(([u, l]) => window.mountPanel(u, l), [user, language]),
      setHass: (user, language) => page.evaluate(([u, l]) => window.setHass(u, l), [user, language]),
      hold: (command) => page.evaluate((c) => window.fake.holds.add(c), command),
      unhold: (command) => page.evaluate((c) => window.fake.holds.delete(c), command),
      release: (index) => page.evaluate((i) => window.fake.release(i), index),
      fail: (index, code) => page.evaluate(([i, c]) => window.fake.fail(i, c), [index, code]),
      calls: () => page.evaluate(() => window.fake.calls.map((c) => ({ ...c }))),
      commands: async () => (await api.calls()).map((c) => c.type.split("/").pop()),
      text: () => page.evaluate(() => window.panelText()),
      // Waits for `n` calls of one command; returns the indexes of all of them.
      async waitCalls(command, n) {
        let found = [];
        await base.expect.poll(async () => {
          found = (await api.calls())
            .filter((c) => c.type === `ai_plugin/history/${command}`).map((c) => c.index);
          return found.length;
        }, { message: `waiting for ${n} '${command}' call(s)` }).toBeGreaterThanOrEqual(n);
        return found;
      },
      button: (name) => host.getByRole("button", { name }),
    };
    await use(api);
    base.expect(problems, "page errors / stray requests").toEqual([]);
  },
});

module.exports = {
  test, expect: base.expect, summary, turn, detail, standardData, ORIGIN,
  ADMIN, OTHER_ADMIN, MEMBER, SECRET,
};
