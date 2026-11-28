import { randomUUID } from "node:crypto";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import type { BrowserContext, Page } from "@playwright/test";
import { html, newTicket } from "../editor";
import { expect, test } from "../runtime.fixture";
import { abortOthers, CROSS, EDITOR, FRONTEND, panelFrame, panelOpened, routeEditor, routeSites, SITE, sitePage } from "./panel";

/**
 * The dashboard's sign-in token never reaches the visual editor's panel
 * (#1545). The dashboard's origin (EDITOR here) keeps its sign-in token in its
 * storage, under the dashboard's own key; a page on the same site and a page
 * on another site each open the panel. The token appears in none of the panel's requests and none of
 * its messages to the page. Under the launch override, a frame of the
 * dashboard's origin on the same site can read the token, and one on another
 * site cannot: the first is what makes the check above mean something.
 */

/** The dashboard's token key, read from src/services/api.ts. */
const TOKEN_KEY = (() => {
  const found = readFileSync(join(FRONTEND, "src", "services", "api.ts"), "utf8").match(/TOKEN_STORAGE_KEY = '([^']+)'/);
  if (!found) throw new Error("src/services/api.ts: no TOKEN_STORAGE_KEY");
  return found[1];
})();

const READER = html(
  `<script>parent.postMessage({ read: { ls: localStorage.getItem("${TOKEN_KEY}"), ss: sessionStorage.getItem("${TOKEN_KEY}") } }, "*");</script>`,
);

/** Records, from document start, every message the page's top window gets from the panel's frame. */
async function recordPanelMessages(context: BrowserContext): Promise<void> {
  await context.addInitScript((origin) => {
    if (window.top !== window || location.origin === origin) return;
    const seen: string[] = [];
    (window as unknown as { __fromPanel: string[] }).__fromPanel = seen;
    window.addEventListener("message", (event) => {
      const panel = document.querySelector('iframe[title="Controlvar visual editor"]') as HTMLIFrameElement | null;
      if (event.origin === origin && panel !== null && event.source === panel.contentWindow) seen.push(JSON.stringify(event.data));
    });
  }, EDITOR);
}

/** What a frame of EDITOR, opened in `page`, reads under the token's key. */
async function frameReads(page: Page): Promise<{ ls: string | null; ss: string | null }> {
  return page.evaluate(
    (src) =>
      new Promise<{ ls: string | null; ss: string | null }>((resolve) => {
        window.addEventListener("message", (event) => {
          const data = event.data as { read?: { ls: string | null; ss: string | null } } | null;
          if (data && data.read) resolve(data.read);
        });
        const frame = document.createElement("iframe");
        frame.src = src;
        document.body.appendChild(frame);
      }),
    `${EDITOR}/reader`,
  );
}

for (const [arm, origin] of [
  ["same site", SITE],
  ["cross site", CROSS],
] as const) {
  test(`the dashboard's token is in none of the panel's requests or messages (${arm})`, async ({
    page,
    context,
    browserName,
    visualPackage,
  }) => {
    await abortOthers(context);
    await recordPanelMessages(context);
    const editor = await routeEditor(context, { pages: { "/dashboard": html("", "<p>dashboard</p>"), "/reader": READER } });
    await routeSites(context, visualPackage, { [origin]: { "/a/b": sitePage(origin) } });
    const canary = `canary-${randomUUID()}`;
    await page.goto(`${EDITOR}/dashboard`, { waitUntil: "load" });
    await page.evaluate(
      ([key, value]) => {
        localStorage.setItem(key, value);
        sessionStorage.setItem(key, value);
      },
      [TOKEN_KEY, canary] as const,
    );

    await page.goto(`${origin}/a/b#controlvar-editor=${newTicket()}`, { waitUntil: "load" });
    await panelOpened(await panelFrame(page));

    // In Firefox and WebKit the project's own fixture checks the browser's pair.
    if (browserName === "chromium") {
      const reads = await frameReads(page);
      if (arm === "same site") {
        expect(reads, "precondition: same-site frame cannot see the token").toEqual({ ls: canary, ss: canary });
      } else {
        expect(reads, "precondition: cross-site frame saw the canary").toEqual({ ls: null, ss: null });
      }
    }

    const authorization = editor.api.map((call) => call.headers.authorization ?? "").filter((value) => value.includes(canary));
    expect(authorization, "Authorization carries the canary").toEqual([]);
    expect(editor.requests.filter((request) => request.includes(canary)), "panel requests that carry the canary").toEqual([]);
    const messages = await page.evaluate(() => (window as unknown as { __fromPanel: string[] }).__fromPanel.slice());
    expect(messages.length, "messages from the panel").toBeGreaterThan(0);
    expect(messages.filter((message) => message.includes(canary)), "panel messages that carry the canary").toEqual([]);
  });
}
