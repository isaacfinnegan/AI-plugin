# History panel browser tests (Playwright)

Real-Chromium tests for `custom_components/ai_plugin/frontend/history-panel.js`.
They load the **actual production file** (read from disk at test time, never a
copy) into a real browser and replace only Home Assistant's `hass.callWS` with
an in-page fake whose responses a test can hold, release and fail in any order.

This directory is self-contained: its own `package.json`, lockfile, config and
`.gitignore`. It does not touch the Python suite, `tests/frontend/` (the
dependency-free `node --test` unit tests, which keep running as before) or
`.github/workflows/test.yml`.

## Run

```sh
cd tests/browser
npm ci                    # installs @playwright/test, pinned to 1.65.0 by the lockfile
npx playwright install chromium          # once per Playwright version (add --with-deps on bare Linux)
npm test                  # same as: npx playwright test
```

From the repo root without `cd`: `npx --prefix tests/browser playwright test -c tests/browser`.

Useful variants: `npx playwright test race.spec.js`, `--headed`, `--debug`,
`--repeat-each=5` (flakiness check), `npx playwright show-trace <trace.zip>`
(traces are kept for failures in `test-results/`, which is git-ignored).

Playwright's bundled Chromium revision is tied to the Playwright version. If
the matching build cannot be downloaded, use a locally installed Chrome:
`PW_CHROMIUM_CHANNEL=chrome npm test`.

## Coverage

| File | Covers |
|---|---|
| `admin.spec.js` | list/select/open transcript, integration switch, refresh, clear with confirm / decline / failure, list failure, unloaded integration fallback, German strings, no browser-side persistence, routine `hass` updates not reloading |
| `nonadmin.spec.js` | denial only, **zero** WebSocket calls, localisation, missing/odd `is_admin` values |
| `race.spec.js` | refresh vs clear in both orders, stale transcript after clear, reverse-order responses, integration switch with pending detail, unmount with pending answers, double clear |
| `injection.spec.js` | 9 hostile payloads in every server-supplied field (prompt, partial, final, error, state, timestamps, events, titles, ids); asserts no script ran, no dialog, no stray request, only the panel's own tags in the DOM |
| `identity.spec.js` | admin to member, admin to other admin, member to admin, same id with changed flag; state wiped **in the same task** as the `hass` swap; late answers and a late clear from the old identity are dropped |

## How races are made deterministic

`panel.hold("list")` makes every later `list` call wait; the test then releases
calls by index in whatever order it wants (`panel.release(i)`, `panel.fail(i,
code)`). The fake computes the server's answer when the call is made, so a held
refresh really carries pre-clear data, as in production. A `clear` takes effect
when its response is released.

Assertions are on what the user can see plus the exact request sequence, not on
internal fields (a few identity tests read the element's fields to prove
synchronous invalidation).

Any page error, `console.error`, unexpected request or request to another
origin fails the test (fixture teardown).

## Proof the tests can fail

`./mutation-check.sh` applies 11 deliberate regressions, one at a time, to a
temporary copy of the panel (via `HISTORY_PANEL_JS`) and expects the suite to
go red for each. A `SURVIVED` line is a coverage gap; `SKIP` means the panel's
source changed and a pattern needs updating. Production code is never edited.

## Known production defect pinned by these tests

`history-panel.js` gates loading on `is_admin === true` (`set hass`) but gates
the admin UI on truthiness (`render()`, the `!this._hass?.user?.is_admin`
line). With `is_admin: "true"` or `1` the panel shows the selector, Refresh and
Clear (empty), not the denial. Nothing leaks (no data is requested and the
server enforces admin), but the two gates disagree. These two cases are marked
`test.fail()` in `nonadmin.spec.js`, so the suite is green today and goes red
as soon as `render()` is made strict; then delete the marker. Fixing it was out
of scope (no production changes).

## CI job to add (not applied, workflow is owned by others)

```yaml
  browser:
    runs-on: ubuntu-latest
    defaults:
      run:
        working-directory: tests/browser
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-node@v4
        with:
          node-version: "22"
          cache: npm
          cache-dependency-path: tests/browser/package-lock.json
      - run: npm ci
      - run: npx playwright install --with-deps chromium
      - run: npm test
      - if: failure()
        uses: actions/upload-artifact@v4
        with:
          name: playwright-traces
          path: tests/browser/test-results/
```

`CI=true` (set by Actions) enables one retry, `forbidOnly` and the GitHub
reporter. The suite needs no server, no Home Assistant and no network beyond
the one-time browser download.
