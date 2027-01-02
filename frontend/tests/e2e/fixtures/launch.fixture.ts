import { test as base, expect, type Browser } from "@playwright/test";
import { launchOptions, PAINT_HOLDING, STORAGE_PARTITIONING } from "../launch";

/**
 * V112's first half (#1545): the browser the `launch` project's specs run in
 * disables neither paint holding nor third-party storage partitioning, and
 * its only `--disable-features=` argument is the override's.
 *
 * An automatic fixture at worker scope, so it reads the browser this test
 * process launched for its specs, once, before the first test runs. A
 * config-wide `globalSetup` would launch a browser of its own and check that
 * one instead. Specs of the `launch` project import `test` and `expect` from
 * this file.
 *
 * The command line comes from CDP `SystemInfo.getInfo`. On the Chromium
 * Headless Shell that Playwright 1.64.0 installs (156.0.8078.4),
 * `Browser.getBrowserCommandLine` answers "Command line not returned because
 * --enable-automation not set" and `chrome://version` does not load
 * (ERR_INVALID_URL). An empty command line, or one with no
 * `--disable-features=` argument (the override always passes one), fails
 * here instead of passing with nothing to look at.
 *
 * Last, the command line must carry exactly one `--disable-features=`
 * argument, the override's. Chromium applies only the last such argument, so
 * when `ignoreDefaultArgs` stops matching (a Playwright bump that changes the
 * default list), Playwright's default stays in front of the override's, the
 * override's list still wins, and both features stay on: the checks above
 * and the canary pair all pass. This check is the one that fails then, and
 * also when something adds a `--disable-features=` of its own.
 */

/** The value of every `--disable-features=` argument, in command-line order. */
function disableFeaturesValues(commandLine: string): string[] {
  return commandLine
    .split(/\s+/)
    .map((arg) => arg.replace(/^"|"$/g, ""))
    .filter((arg) => arg.startsWith("--disable-features="))
    .map((arg) => arg.slice("--disable-features=".length));
}

async function browserCommandLine(browser: Browser): Promise<string> {
  const session = await browser.newBrowserCDPSession();
  try {
    const { commandLine } = await session.send("SystemInfo.getInfo");
    return commandLine;
  } finally {
    await session.detach();
  }
}

/**
 * Firefox and WebKit have no CDP command line to read. In those two each
 * worker checks its canary pair instead, as measured (#1545): a top-level
 * page on A (localhost:4300) stores a canary in localStorage and
 * sessionStorage; a frame of A under a page on the same site
 * (localhost:4100) and one under a page on another site (127.0.0.1:4100)
 * read it back.
 *   Firefox, network.cookie.cookieBehavior 5: the same site reads both; the
 *   other site reads neither.
 *   WebKit: the same site reads localStorage; the other site reads
 *   localStorage and not sessionStorage.
 * A browser whose pair differs fails every test of the worker.
 */
const PAIRS: Record<string, { same: [boolean, boolean]; cross: [boolean, boolean] }> = {
  firefox: { same: [true, true], cross: [false, false] },
  webkit: { same: [true, false], cross: [true, false] },
};

async function canaryPair(browser: Browser, browserName: string): Promise<void> {
  const expected = PAIRS[browserName];
  if (expected === undefined) throw new Error(`no canary pair for ${browserName}`);
  const A = "http://localhost:4300";
  const canary = `canary-${Math.random().toString(36).slice(2)}`;
  const reader = `<!doctype html><script>parent.postMessage({ pair: [localStorage.getItem("cv-pair"), sessionStorage.getItem("cv-pair")] }, "*");</script>`;
  const embedder = `<!doctype html><body><script>addEventListener("message", function (e) { if (e.data && e.data.pair) window.__pair = e.data.pair; });</script><iframe src="${A}/read"></iframe></body>`;
  const context = await browser.newContext();
  try {
    await context.route("**/*", async (route) => {
      const url = new URL(route.request().url());
      if (url.origin === A && url.pathname === "/top") await route.fulfill({ contentType: "text/html", body: "<!doctype html><p>A</p>" });
      else if (url.origin === A && url.pathname === "/read") await route.fulfill({ contentType: "text/html", body: reader });
      else if (url.pathname === "/embed") await route.fulfill({ contentType: "text/html", body: embedder });
      else await route.abort();
    });
    const page = await context.newPage();
    await page.goto(`${A}/top`);
    await page.evaluate((value) => {
      localStorage.setItem("cv-pair", value);
      sessionStorage.setItem("cv-pair", value);
    }, canary);
    const read = async (embedderOrigin: string): Promise<[boolean, boolean]> => {
      await page.goto(`${embedderOrigin}/embed`);
      await page.waitForFunction(() => (window as unknown as { __pair?: unknown }).__pair !== undefined);
      const pair = await page.evaluate(() => (window as unknown as { __pair: [string | null, string | null] }).__pair);
      return [pair[0] === canary, pair[1] === canary];
    };
    const same = await read("http://localhost:4100");
    const cross = await read("http://127.0.0.1:4100");
    if (browserName === "firefox" && (cross[0] || cross[1])) throw new Error(`cross-site frame saw canary: ${JSON.stringify(cross)}`);
    if (JSON.stringify({ same, cross }) !== JSON.stringify(expected)) {
      throw new Error(`${browserName} canary pair ${JSON.stringify({ same, cross })} != ${JSON.stringify(expected)}`);
    }
  } finally {
    await context.close();
  }
}

export const test = base.extend<object, { launchFeatures: void }>({
  launchFeatures: [
    async ({ browser }, use) => {
      const name = browser.browserType().name();
      if (name !== "chromium") {
        await canaryPair(browser, name);
        await use();
        return;
      }
      const commandLine = await browserCommandLine(browser);
      const values = disableFeaturesValues(commandLine);
      if (values.length === 0) {
        throw new Error(
          `the browser's command line has no --disable-features= argument: ${JSON.stringify(commandLine.slice(0, 300))}`,
        );
      }
      for (const feature of [PAINT_HOLDING, STORAGE_PARTITIONING]) {
        const hit = values.find((value) => value.split(",").includes(feature));
        if (hit !== undefined) {
          throw new Error(`${feature} disabled (--disable-features=${hit})`);
        }
      }
      const expected = (launchOptions.args ?? []).filter((arg) => arg.startsWith("--disable-features="));
      if (values.length !== 1 || `--disable-features=${values[0]}` !== expected[0]) {
        throw new Error(`the override no longer replaces the default list: ${JSON.stringify(values)}`);
      }
      await use();
    },
    { scope: "worker", auto: true },
  ],
});

export { expect };
