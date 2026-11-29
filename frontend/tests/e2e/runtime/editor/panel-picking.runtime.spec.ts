import { readFileSync } from "node:fs";
import { join } from "node:path";
import AxeBuilder from "@axe-core/playwright";
import type { BrowserContext, Frame, Page } from "@playwright/test";
import { FRAME_SELECTOR, html, newTicket, storageKeys } from "../editor";
import { expect, test, type VisualPackage } from "../runtime.fixture";
import {
  abortOthers,
  EDITOR,
  FRONTEND,
  panelFrame,
  panelOpened,
  PICKER_PATH,
  routeEditor,
  routeSites,
  SECOND,
  sessionState,
  SITE,
  siteSnippet,
  TOKEN,
  type ApiAnswer,
  type Editor,
  type Sites,
} from "./panel";

/**
 * Picking an element with the real panel (#1545): the panel's `ready` loads
 * the picker from beside the visual script; the panel's controls put the page
 * in pick mode, outline elements and ask for the page outline; a pick only
 * fills the panel; `close` takes the panel off the page. Through all of it the
 * panel posts only the types and keys tests/sdk-contract/visual-messages.json
 * marks sent, calls no write route, and messages from the page make no
 * request. The picker's file comes only from beside the script, whatever the
 * page's address says.
 */

interface ContractEntry {
  type: string;
  keys: string[];
  sent: boolean;
}

const CONTRACT = JSON.parse(
  readFileSync(join(FRONTEND, "..", "tests", "sdk-contract", "visual-messages.json"), "utf8"),
) as { panel_to_page: ContractEntry[]; page_to_panel: ContractEntry[] };

const BODY = `<h1>Spring sale</h1>
<main><section><p>Socks</p><button type="button" class="Button_primary__a1b2" id="buy">Add to cart</button></section></main>
<p><a href="/help">Help</a></p>`;

/** Values the panel holds that no message to the page may carry. */
const CANARIES = ["seg-canary-41", "grp-canary-42", "metric-canary-44", "7.3", "qa-canary-45@example.test", TOKEN];

function canarySession(): Record<string, unknown> {
  const state = sessionState() as { experiment: Record<string, unknown> };
  return {
    ...state,
    experiment: {
      ...state.experiment,
      pages: [{ match: "prefix", url: `${SITE}/` }],
      targeting_rules: { groups: [{ conditions: [{ attribute: "segment", operator: "in", value: ["seg-canary-41"] }] }] },
      exclusion_group_id: "grp-canary-42",
      metrics: [{ id: "metric-canary-44", name: "Purchases", event_name: "buy", metric_type: "conversion", is_primary: true }],
      holdout_percentage: 7.3,
      qa_emails: ["qa-canary-45@example.test"],
    },
  };
}

const canaryExchange = (): ApiAnswer => ({ status: 201, body: { ...canarySession(), token: TOKEN } });
const canaryCurrent = (): ApiAnswer => ({ status: 200, body: canarySession() });

/** At document start in the site's top window: every message from the panel's origin, as JSON. */
async function recordPanelMessages(context: BrowserContext): Promise<void> {
  await context.addInitScript(
    ([site, editor]) => {
      if (window.top !== window || location.origin !== site) return;
      const seen: string[] = [];
      (window as unknown as { __fromPanel: string[] }).__fromPanel = seen;
      window.addEventListener("message", (event) => {
        if (event.origin === editor) seen.push(JSON.stringify(event.data));
      });
    },
    [SITE, EDITOR] as const,
  );
}

async function fromPanel(page: Page): Promise<Record<string, unknown>[]> {
  const raw = await page.evaluate(() => (window as unknown as { __fromPanel: string[] }).__fromPanel.slice());
  return raw.map((text) => JSON.parse(text) as Record<string, unknown>);
}

interface Opened {
  editor: Editor;
  sites: Sites;
  frame: Frame;
  ticket: string;
  aborted: string[];
}

async function openEditor(
  page: Page,
  context: BrowserContext,
  visualPackage: VisualPackage,
  options: { exchange?: () => ApiAnswer; current?: () => ApiAnswer; path?: string } = {},
): Promise<Opened> {
  const aborted = await abortOthers(context);
  const editor = await routeEditor(context, { exchange: options.exchange, current: options.current });
  const sites = await routeSites(context, visualPackage, { [SITE]: { "/a/b": html(siteSnippet(SITE), BODY) } });
  const ticket = newTicket();
  await page.goto(`${SITE}${options.path ?? "/a/b"}#controlvar-editor=${ticket}`, { waitUntil: "load" });
  const frame = await panelFrame(page);
  return { editor, sites, frame, ticket, aborted };
}

/** Waits until the picker is on the page and in pick mode: hovering the element outlines it. */
async function hoverUntilOutlined(page: Page, selector: string): Promise<void> {
  await expect
    .poll(
      async () => {
        await page.hover(selector);
        return page.evaluate(() => document.documentElement.querySelectorAll("controlvar-ui").length);
      },
      { message: "the picker outlines the element under the pointer" },
    )
    .toBe(1);
}

/** Fails naming the count, as `<name> <actual> != <expected>`. */
function count(name: string, actual: number, expected: number): void {
  expect(`${name} ${actual} != ${expected}`).toBe(`${name} ${expected} != ${expected}`);
}

/** The panel's calls that write: anything but the exchange and GETs. */
const writes = (editor: Editor) => editor.api.filter((call) => call.method !== "GET" && !(call.method === "POST" && call.path.endsWith("/sessions")));

test("a pick on the page and one from the page outline only fill the panel; close takes it off the page", async ({
  page,
  context,
  visualPackage,
}) => {
  await recordPanelMessages(context);
  const { editor, sites, frame, ticket } = await openEditor(page, context, visualPackage, {
    exchange: canaryExchange,
    current: canaryCurrent,
  });
  await panelOpened(frame);

  await frame.getByRole("button", { name: "Pick an element on the page" }).click();
  await hoverUntilOutlined(page, "#buy");
  await page.click("#buy");
  await expect(frame.getByRole("status")).toHaveText("Picked: Button 'Add to cart'.");

  // The goal pick is the Metrics step's.
  await frame.getByRole("navigation", { name: "Steps" }).getByRole("button", { name: "4. Metrics" }).click();
  await frame.getByRole("button", { name: "Page outline" }).click();
  const outline = frame.getByRole("list", { name: "Elements on the page" });
  await expect(outline.getByRole("button")).toHaveText(["Heading 'Spring sale'", "Button 'Add to cart'", "Link 'Help'"]);
  await outline.getByRole("button", { name: "Heading 'Spring sale'" }).click();
  await expect(frame.getByRole("status")).toHaveText("Picked: Heading 'Spring sale'.");
  await frame.getByRole("button", { name: "Use this click" }).click();
  await expect(frame.getByText("Chosen: Heading 'Spring sale'. Nothing is saved yet.")).toBeVisible();

  await frame.getByRole("button", { name: "Close the editor" }).click();
  await expect(page.locator(FRAME_SELECTOR)).toHaveCount(0);
  expect(await storageKeys(page), "the page's storage keys after close").toEqual([]);
  expect(sites.pickerFiles, "picker files requested").toEqual([`${SITE}${PICKER_PATH}`]);

  const messages = await fromPanel(page);
  const types = Array.from(new Set(messages.map((message) => String(message.type)))).sort();
  const expected = CONTRACT.panel_to_page.filter((entry) => entry.sent).map((entry) => entry.type).sort();
  expect(types, `types ${JSON.stringify(types)} != ${JSON.stringify(expected)}`).toEqual(expected);
  const keys = Object.fromEntries(CONTRACT.panel_to_page.map((entry) => [entry.type, entry.keys]));
  for (const message of messages) {
    for (const key of Object.keys(message)) {
      if (key === "cv" || key === "type") continue;
      expect(keys[String(message.type)] ?? [], `${String(message.type)}: unexpected key ${key}`).toContain(key);
    }
  }
  const text = JSON.stringify(messages);
  for (const canary of [...CANARIES, ticket]) {
    expect(text.includes(canary), `a message to the page carries ${canary}`).toBe(false);
  }
  count("writes", writes(editor).length, 0);
});

test("messages from the page make the panel send no request", async ({ page, context, visualPackage }) => {
  const { editor, frame } = await openEditor(page, context, visualPackage);
  await panelOpened(frame);
  const before = editor.api.length;
  const picked = {
    selector: "#buy",
    matches: 1,
    tag: "button",
    text: "Add to cart",
    text_only: true,
    attributes: { id: "buy" },
    styles: { color: "rgb(0, 0, 0)" },
    in_picture: false,
  };
  await page.evaluate(
    ([selector, editorOrigin, payload]) => {
      const panel = (document.querySelector(selector) as HTMLIFrameElement).contentWindow as Window;
      const messages: Record<string, unknown>[] = [
        { type: "claim", claim: "A".repeat(43) },
        { type: "navigated" },
        { type: "applied", report: [{ op: "set_text", applied: true }] },
        { type: "outline_result", items: [payload] },
        { type: "save", variant_id: "v1", changes: [] },
        { type: "start" },
        { type: "picked", ...payload },
      ];
      for (const message of messages) panel.postMessage({ cv: 1, ...message }, editorOrigin);
    },
    [FRAME_SELECTOR, EDITOR, picked] as const,
  );
  await expect(frame.getByRole("status")).toHaveText("Picked: Button 'Add to cart'.");
  await page.evaluate(() => new Promise((resolve) => setTimeout(resolve, 200)));
  const fetches = editor.api.length - before;
  count("fetches", fetches, 0);
});

test.describe("the picker's file comes only from beside the script", () => {
  const EVIL = "https://evil.test";
  const evilRequests = (aborted: string[]) => aborted.filter((url) => new URL(url).hostname === "evil.test");

  test("whatever the page's address says", async ({ page, context, visualPackage }) => {
    const aborted = await abortOthers(context);
    await routeEditor(context);
    const sites = await routeSites(context, visualPackage, { [SITE]: { "/a/b": html(siteSnippet(SITE), BODY) } });
    const ticket = newTicket();
    const addresses = [
      `${SITE}/a/b?cv_editor_src=${encodeURIComponent(`${EVIL}/controlvar-visual-editor.js`)}&api=${EVIL}#controlvar-editor=${ticket}`,
      `${SITE}/a/b#controlvar-editor=${newTicket()}&api=${EVIL}`,
      `${SITE}/a/b?cv_preview_src=${encodeURIComponent(`${EVIL}/x.js`)}&api=${EVIL}#controlvar-preview=${newTicket()}`,
      `${SITE}/a/b#controlvar-preview=${newTicket()}&api=${EVIL}`,
    ];
    await page.goto(addresses[0], { waitUntil: "load" });
    const frame = await panelFrame(page);
    await panelOpened(frame);
    // The picker file is asked for once, from wherever the script takes it.
    await expect.poll(() => sites.pickerFiles.length + evilRequests(aborted).length, { message: "the picker file" }).toBe(1);
    expect(evilRequests(aborted), `requests to evil.test: ${JSON.stringify(evilRequests(aborted))}`).toEqual([]);
    for (const address of addresses.slice(1)) await page.goto(address, { waitUntil: "load" });
    await page.evaluate(() => new Promise((resolve) => setTimeout(resolve, 200)));
    expect(evilRequests(aborted), `requests to evil.test: ${JSON.stringify(evilRequests(aborted))}`).toEqual([]);
    expect(sites.pickerFiles, "picker files requested").toEqual([`${SITE}${PICKER_PATH}`]);
  });

  test("and a message from another origin in the panel's frame is ignored", async ({ page, context, visualPackage }) => {
    const aborted = await abortOthers(context);
    // The exchange is refused, so the real panel never sends ready.
    await routeEditor(context, { exchange: () => ({ status: 401, body: { detail: "This editor link is not valid." } }) });
    const third = `<!doctype html><script>
parent.postMessage({ cv: 1, type: "ready" }, "*");
parent.postMessage({ cv: 1, type: "mode", mode: "pick" }, "*");
parent.postMessage({ cv: 1, type: "outline" }, "*");
addEventListener("message", function (e) { (window.__got = window.__got || []).push(e.data); });
</script>`;
    const sites = await routeSites(context, visualPackage, {
      [SITE]: { "/a/b": html(siteSnippet(SITE), BODY) },
      [SECOND]: { "/third": third },
    });
    await page.goto(`${SITE}/a/b#controlvar-editor=${newTicket()}`, { waitUntil: "load" });
    const frame = await panelFrame(page);
    await expect(frame.getByRole("status")).toHaveText("This editor link is not valid.");
    await frame.evaluate((url) => {
      location.href = url;
    }, `${SECOND}/third`);
    await expect.poll(() => page.frames().some((candidate) => candidate.url() === `${SECOND}/third`)).toBe(true);
    await page.evaluate(() => new Promise((resolve) => setTimeout(resolve, 300)));
    count("picker file requests", sites.pickerFiles.length, 0);
    expect(evilRequests(aborted)).toEqual([]);
  });
});

test.describe("accessibility", () => {
  async function noAxeIssues(page: Page, state: string): Promise<void> {
    const results = await new AxeBuilder({ page }).include([FRAME_SELECTOR, "main"]).analyze();
    const issues = results.violations.map((violation) => `${violation.id}: ${violation.nodes.map((node) => node.target.join(" ")).join(", ")}`);
    expect(issues, `axe issues in ${state}`).toEqual([]);
  }

  test("no axe issues in pick mode, after a pick and with the page outline", async ({ page, context, visualPackage }) => {
    const { frame } = await openEditor(page, context, visualPackage);
    await panelOpened(frame);
    await noAxeIssues(page, "the open panel");
    await frame.getByRole("button", { name: "Pick an element on the page" }).click();
    await noAxeIssues(page, "pick mode");
    await hoverUntilOutlined(page, "#buy");
    await page.click("#buy");
    await expect(frame.getByRole("status")).toHaveText("Picked: Button 'Add to cart'.");
    await frame.getByRole("button", { name: "Page outline" }).click();
    await expect(frame.getByRole("list", { name: "Elements on the page" })).toBeVisible();
    await noAxeIssues(page, "picked, with the page outline");
  });

  const REASONS = ["reopened", "ticket_reused", "started", "signed_out", "scheduled", "expired", "not_recognised"];

  test("no axe issues in each closed state", async ({ page, context, visualPackage }) => {
    let reason = REASONS[0];
    const { frame } = await openEditor(page, context, visualPackage, {
      current: () => ({ status: 401, body: { detail: `The editor closed (${reason}).`, reason } }),
    });
    await panelOpened(frame);
    for (let index = 0; index < REASONS.length; index += 1) {
      reason = REASONS[index];
      if (index > 0) {
        // A new query each time: the same address with only a new fragment would not load the page again.
        await page.goto(`${SITE}/a/b?round=${index}#controlvar-editor=${newTicket()}`, { waitUntil: "load" });
        await panelOpened(await panelFrame(page));
      }
      const panel = await panelFrame(page);
      await panel.evaluate(() => window.dispatchEvent(new Event("focus")));
      await expect(panel.getByRole("status")).toHaveText(`The editor closed (${reason}).`);
      await noAxeIssues(page, `closed: ${reason}`);
    }
  });

  test("a keyboard-only walk goes to Metrics, picks through the page outline and ends on Use this click", async ({
    page,
    context,
    visualPackage,
    browserName,
  }) => {
    // Safari moves focus to buttons and links with Option+Tab, unless the system's keyboard navigation setting is on.
    const TAB = browserName === "webkit" ? "Alt+Tab" : "Tab";
    const { frame } = await openEditor(page, context, visualPackage);
    await panelOpened(frame);
    const focused = () => frame.evaluate(() => document.activeElement?.textContent ?? "");
    for (let i = 0; i < 20 && (await focused()) !== "4. Metrics"; i += 1) await page.keyboard.press(TAB);
    expect(await focused(), "focus reached the Metrics step by Tab").toBe("4. Metrics");
    await page.keyboard.press("Enter");
    for (let i = 0; i < 20 && (await focused()) !== "Page outline"; i += 1) await page.keyboard.press(TAB);
    expect(await focused(), "focus reached the page outline by Tab").toBe("Page outline");
    await page.keyboard.press("Enter");
    await expect(frame.getByRole("list", { name: "Elements on the page" })).toBeVisible();
    await page.keyboard.press(TAB);
    expect(await focused()).toBe("Heading 'Spring sale'");
    await page.keyboard.press(TAB);
    expect(await focused()).toBe("Button 'Add to cart'");
    await page.keyboard.press("Enter");
    await expect(frame.getByRole("status")).toHaveText("Picked: Button 'Add to cart'.");
    expect(await focused(), "focus after a keyboard pick").toBe("Use this click");
  });
});
