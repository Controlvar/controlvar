import { devices, defineConfig } from "@playwright/test";
import base from "./playwright.config";

/**
 * The visual editor's specs in Firefox and WebKit (#1545).
 *
 * The page-runtime project of playwright.config.ts runs every
 * `*.runtime.spec.ts` in Chromium. This configuration runs the editor's own
 * specs, tests/e2e/runtime/editor, again in two more browsers, as two
 * projects:
 *   - `editor-firefox` — Desktop Firefox with
 *     `network.cookie.cookieBehavior` 5, Firefox's own default (Playwright's
 *     Firefox starts with 4).
 *   - `editor-webkit` — Desktop Safari.
 * Everything else (the served export, the API it passes /api on to, the
 * timeouts, the retry) is playwright.config.ts's. In Firefox and WebKit the
 * launch fixture checks each browser's storage pair instead of Chromium's
 * command line (tests/e2e/fixtures/launch.fixture.ts).
 *
 * Browser E2E runs each project after the page-runtime specs, with a listing
 * and a JSON report, and checks the two with
 * `scripts/check_page_runtime_run.py --project <name>`:
 *   npx playwright test -c playwright.editor.config.ts --project=editor-firefox
 * Its own file so that playwright.config.ts keeps one project per spec.
 */
export default defineConfig({
  ...base,
  testDir: "./tests/e2e/runtime/editor",
  testMatch: /\.runtime\.spec\.ts$/,
  projects: [
    {
      name: "editor-firefox",
      use: { ...devices["Desktop Firefox"], launchOptions: { firefoxUserPrefs: { "network.cookie.cookieBehavior": 5 } } },
    },
    {
      name: "editor-webkit",
      use: { ...devices["Desktop Safari"] },
    },
  ],
});
