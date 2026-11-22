// Standalone config: run from tests/browser (`npm test`) or with
// `npx playwright test -c tests/browser`. No dev server is needed; the specs
// serve the real panel file through page.route().
const { defineConfig, devices } = require("@playwright/test");

module.exports = defineConfig({
  testDir: __dirname,
  testMatch: /.*\.spec\.js$/,
  fullyParallel: true,
  forbidOnly: !!process.env.CI,
  retries: process.env.CI ? 1 : 0,
  reporter: process.env.CI ? [["list"], ["github"]] : "list",
  timeout: 20_000,
  expect: { timeout: 5_000 },
  outputDir: "test-results",
  use: {
    ...devices["Desktop Chrome"],
    // Playwright's own bundled Chromium; override with PW_CHROMIUM_CHANNEL=chrome
    // to use a locally installed Chrome when the bundled build is unavailable.
    channel: process.env.PW_CHROMIUM_CHANNEL || undefined,
    trace: "retain-on-failure",
    serviceWorkers: "block",
  },
  projects: [{ name: "chromium" }],
});
