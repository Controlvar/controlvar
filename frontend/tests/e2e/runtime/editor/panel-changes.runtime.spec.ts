import { readFileSync } from "node:fs";
import { join } from "node:path";
import AxeBuilder from "@axe-core/playwright";
import type { BrowserContext, Frame, Page } from "@playwright/test";
import { FRAME_SELECTOR, html, newTicket } from "../editor";
import { expect, test, type VisualPackage } from "../runtime.fixture";
import {
  abortOthers,
  EDITOR,
  EMPTY_STORES,
  EXPERIMENT,
  FRONTEND,
  panelFrame,
  panelOpened,
  routeEditor,
  routeSites,
  sessionState,
  SESSIONS_PATH,
  SITE,
  siteSnippet,
  storesOf,
  TOKEN,
  type ApiAnswer,
  type ApiCall,
  type Editor,
  type Sites,
} from "./panel";

/**
 * The visual editor's page changes with the real panel (#1545), the API
 * stubbed: Save sends exactly one PUT for a click on it or for Enter in the
 * last field, and none for a form submitted without a click or for any
 * message from the page; the page previews each change as a visitor's page
 * would and records nothing; the messages are the contract's; nothing is
 * kept in the panel's storage after a save; the step has no axe issue, and a
 * keyboard-only walk picks, edits text and saves.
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
<main><section><p>Socks</p><button type="button" id="buy">Add to cart</button></section></main>
<p><a id="help" href="/help">Help</a></p>`;

const CHANGES_PATH = /^\/api\/v1\/visual-editor\/sessions\/current\/variants\/([^/]+)\/changes$/;
/** Values the panel holds that no message to the page may carry. */
const CANARIES = ["seg-canary-41", "grp-canary-42", "metric-canary-44", "7.3", "qa-canary-45@example.test", TOKEN];

function session(bChanges: unknown[], round = 0): Record<string, unknown> {
  const state = sessionState([SITE]) as { experiment: Record<string, unknown> };
  return {
    ...state,
    expires_at: "2099-01-01T00:00:00Z",
    experiment: {
      ...state.experiment,
      ...EXPERIMENT,
      pages: [{ match: "prefix", url: `${SITE}/` }],
      targeting_rules: { groups: [{ conditions: [{ attribute: "segment", operator: "in", value: ["seg-canary-41"] }] }] },
      exclusion_group_id: "grp-canary-42",
      metrics: [{ id: "metric-canary-44", event_name: "buy" }],
      holdout_percentage: 7.3,
      qa_emails: ["qa-canary-45@example.test"],
      variants: [
        { id: `v-control-${round}`, name: "Control", is_control: true, traffic_allocation: 50, visual_changes: null },
        { id: `v-b-${round}`, name: "Variant B", is_control: false, traffic_allocation: 50, visual_changes: { version: 1, changes: bChanges } },
      ],
    },
  };
}

interface Opened {
  editor: Editor;
  sites: Sites;
  frame: Frame;
  saves: ApiCall[];
}

/**
 * Opens the editor on SITE with Variant B holding `bChanges`; each save answers with the saved list and new
 * ids, or with `refuse` when given.
 */
async function openEditor(
  page: Page,
  context: BrowserContext,
  visualPackage: VisualPackage,
  bChanges: unknown[] = [],
  refuse?: ApiAnswer,
): Promise<Opened> {
  await abortOthers(context);
  const saves: ApiCall[] = [];
  const editor = await routeEditor(context, {
    exchange: (): ApiAnswer => ({ status: 201, body: { ...session(bChanges), token: TOKEN } }),
    current: (): ApiAnswer => ({ status: 200, body: session(bChanges) }),
    save: (call): ApiAnswer => {
      saves.push(call);
      if (refuse) return refuse;
      const saved = (call.body as { changes: unknown[] }).changes;
      return { status: 200, body: session(saved, saves.length) };
    },
  });
  const sites = await routeSites(context, visualPackage, { [SITE]: { "/a/b": html(siteSnippet(SITE), BODY), "/a/c": html(siteSnippet(SITE), BODY) } });
  await page.goto(`${SITE}/a/b#controlvar-editor=${newTicket()}`, { waitUntil: "load" });
  const frame = await panelFrame(page);
  await panelOpened(frame);
  return { editor, sites, frame, saves };
}

/** Picks `name` from the page outline. */
async function pickFromOutline(frame: Frame, name: string): Promise<void> {
  await frame.getByRole("button", { name: "Page outline" }).click();
  await frame.getByRole("list", { name: "Elements on the page" }).getByRole("button", { name }).click();
  await expect(frame.getByRole("group", { name: "Change this element" })).toBeVisible();
}

/** Fails naming the count, as `<name> <actual> != <expected>`. */
function count(name: string, actual: number, expected: number): void {
  expect(`${name} ${actual} != ${expected}`).toBe(`${name} ${expected} != ${expected}`);
}

const settle = (page: Page) => page.evaluate(() => new Promise((resolve) => setTimeout(resolve, 300)));

test("Save sends one PUT for a click and one for Enter in the last field, none for a form submitted without a click or a click made by script", async ({
  page,
  context,
  visualPackage,
}) => {
  const { frame, saves } = await openEditor(page, context, visualPackage);
  await pickFromOutline(frame, "Heading 'Spring sale'");
  await frame.getByRole("button", { name: "Edit text" }).click();
  const field = frame.getByLabel("Text", { exact: true });

  await field.fill("Free shipping today");
  await field.press("Enter");
  await expect(frame.getByTestId("visual-editor-save-status")).toHaveText("All changes saved");
  await settle(page);
  count("Enter", saves.length, 1);

  await field.fill("Free shipping all week");
  await frame.getByRole("button", { name: "Save" }).click();
  await expect(frame.getByTestId("visual-editor-save-status")).toHaveText("All changes saved");
  await settle(page);
  count("Save", saves.length, 2);

  await field.fill("Free shipping on Sundays");
  await frame.evaluate(() => (document.querySelector("form") as HTMLFormElement).requestSubmit());
  await settle(page);
  count("requestSubmit", saves.length, 2);

  await frame.evaluate(() => (document.querySelector('button[type="submit"]') as HTMLButtonElement).click());
  await settle(page);
  count("script click", saves.length, 2);

  expect(saves.map((call) => CHANGES_PATH.exec(call.path)?.[1])).toEqual(["v-b-0", "v-b-1"]);
  expect(saves[1].body).toEqual({ version: 1, changes: [{ op: "set_text", selector: expect.any(String), text: "Free shipping all week" }] });
});

test("messages from the page, with full payloads, write nothing; then one Save click writes once", async ({ page, context, visualPackage }) => {
  const { frame, saves, editor } = await openEditor(page, context, visualPackage);
  await pickFromOutline(frame, "Heading 'Spring sale'");
  await frame.getByRole("button", { name: "Hide" }).click();
  const before = editor.api.length;
  await page.evaluate(
    ([selector, editorOrigin]) => {
      const panel = (document.querySelector(selector) as HTMLIFrameElement).contentWindow as Window;
      const picked = { selector: "#buy", matches: 1, tag: "button", text: "Add to cart", text_only: true, attributes: { id: "buy" }, styles: {}, in_picture: false };
      const messages: Record<string, unknown>[] = [
        { type: "picked", ...picked },
        { type: "navigated" },
        { type: "applied", report: { path: "/a/b", results: [{ index: 0, outcome: "applied" }] } },
        { type: "outline_result", items: [picked] },
        { type: "save", variant_id: "v-b-0", changes: [] },
        { type: "start" },
      ];
      for (const message of messages) panel.postMessage({ cv: 1, ...message }, editorOrigin);
    },
    [FRAME_SELECTOR, EDITOR] as const,
  );
  await settle(page);
  count("fetches", editor.api.length - before, 0);
  await frame.getByRole("button", { name: "Save" }).click();
  await expect(frame.getByTestId("visual-editor-save-status")).toHaveText("All changes saved");
  count("Save", saves.length, 1);
});

/** At document start: in the site's top window, every message from the panel; in the panel, every message from the site. */
async function recordMessages(context: BrowserContext): Promise<void> {
  await context.addInitScript(
    ([site, editor]) => {
      const seen: string[] = [];
      (window as unknown as { __messages: string[] }).__messages = seen;
      const from = window.top === window && location.origin === site ? editor : location.origin === editor ? site : null;
      if (from === null) return;
      window.addEventListener("message", (event) => {
        if (event.origin === from) seen.push(JSON.stringify(event.data));
      });
    },
    [SITE, EDITOR] as const,
  );
}

async function messagesIn(target: Page | Frame): Promise<Record<string, unknown>[]> {
  const raw = await target.evaluate(() => (window as unknown as { __messages: string[] }).__messages.slice());
  return raw.map((text) => JSON.parse(text) as Record<string, unknown>);
}

function checkAgainst(messages: Record<string, unknown>[], entries: ContractEntry[], direction: string): void {
  const types = Array.from(new Set(messages.map((message) => String(message.type)))).sort();
  const expected = entries.filter((entry) => entry.sent).map((entry) => entry.type).sort();
  expect(types, `${direction} types ${JSON.stringify(types)} != ${JSON.stringify(expected)}`).toEqual(expected);
  const keys = Object.fromEntries(entries.map((entry) => [entry.type, entry.keys]));
  for (const message of messages) {
    for (const key of Object.keys(message)) {
      if (key === "cv" || key === "type") continue;
      expect(keys[String(message.type)] ?? [], `${String(message.type)}: unexpected key ${key}`).toContain(key);
    }
  }
}

test("every message both ways is a type the contract marks sent, with its keys, and carries none of the panel's values", async ({
  page,
  context,
  visualPackage,
}) => {
  await recordMessages(context);
  const { frame } = await openEditor(page, context, visualPackage, [{ op: "hide", selector: "#help" }]);
  await frame.getByRole("button", { name: "Pick an element on the page" }).click();
  await expect
    .poll(async () => {
      await page.hover("#buy");
      return page.evaluate(() => document.documentElement.querySelectorAll("controlvar-ui").length);
    })
    .toBe(1);
  await page.click("#buy");
  await frame.getByRole("button", { name: "Edit text" }).click();
  await frame.getByLabel("Text", { exact: true }).fill("Buy now");
  await pickFromOutline(frame, "Heading 'Spring sale'");
  await page.evaluate(() => history.pushState({}, "", "/a/c"));
  await frame.getByRole("button", { name: "Save" }).click();
  await expect(frame.getByTestId("visual-editor-save-status")).toHaveText("All changes saved");
  await frame.getByRole("button", { name: "Close the editor" }).click();
  // The page gets `close` as a message, after the click returns.
  await expect.poll(async () => (await messagesIn(page)).some((message) => message.type === "close")).toBe(true);

  const toPage = await messagesIn(page);
  checkAgainst(toPage, CONTRACT.panel_to_page, "panel to page");
  const text = JSON.stringify(toPage);
  for (const canary of CANARIES) expect(text.includes(canary), `a message to the page carries ${canary}`).toBe(false);
});

test("the page's messages to the panel are the contract's, with their keys", async ({ page, context, visualPackage }) => {
  await recordMessages(context);
  const { frame } = await openEditor(page, context, visualPackage, [{ op: "hide", selector: "#help" }]);
  await frame.getByRole("button", { name: "Pick an element on the page" }).click();
  await expect
    .poll(async () => {
      await page.hover("#buy");
      return page.evaluate(() => document.documentElement.querySelectorAll("controlvar-ui").length);
    })
    .toBe(1);
  await page.click("#buy");
  await pickFromOutline(frame, "Heading 'Spring sale'");
  await page.evaluate(() => history.pushState({}, "", "/a/c"));
  await expect.poll(async () => (await messagesIn(frame)).filter((message) => message.type === "applied").length).toBeGreaterThan(1);
  const fromPage = await messagesIn(frame);
  checkAgainst(fromPage, CONTRACT.page_to_panel, "page to panel");
  // `applied`'s report is exactly {path, results}, and each result exactly {index, outcome}.
  for (const message of fromPage.filter((each) => each.type === "applied")) {
    const report = message.report as Record<string, unknown>;
    for (const key of Object.keys(report)) expect(["path", "results"], `applied: unexpected key report.${key}`).toContain(key);
    for (const result of report.results as Record<string, unknown>[]) {
      for (const key of Object.keys(result)) expect(["index", "outcome"], `applied: unexpected key report.results[].${key}`).toContain(key);
    }
  }
});

test("the page previews each change as a visitor's page would, records nothing, and the control gives the page back", async ({
  page,
  context,
  visualPackage,
}) => {
  const { frame, sites, editor } = await openEditor(page, context, visualPackage);
  const before = { site: sites.api.length, editor: editor.api.length };
  await pickFromOutline(frame, "Heading 'Spring sale'");
  await frame.getByRole("button", { name: "Edit text" }).click();
  await frame.getByLabel("Text", { exact: true }).fill("Free shipping today");
  await expect(page.locator("h1")).toHaveText("Free shipping today");
  await frame.getByRole("button", { name: "Style" }).click();
  await frame.getByLabel("Colour", { exact: true }).fill("rgb(11, 122, 62)");
  await expect.poll(() => page.evaluate(() => getComputedStyle(document.querySelector("h1") as Element).color)).toBe("rgb(11, 122, 62)");

  await pickFromOutline(frame, "Button 'Add to cart'");
  await frame.getByRole("button", { name: "Hide" }).click();
  await expect(page.getByRole("button", { name: "Add to cart" })).toHaveCount(0);

  await pickFromOutline(frame, "Link 'Help'");
  await frame.getByRole("button", { name: "Change link" }).click();
  await frame.getByLabel("Link address", { exact: true }).fill(`${SITE}/sale`);
  await expect(page.locator("#help")).toHaveAttribute("href", `${SITE}/sale`);

  count("site requests after previews", sites.api.length - before.site, 0);
  // The panel reads the session again when its window gets focus (the first click in it); nothing else may follow a preview.
  const sessionRead = (call: ApiCall) => call.method === "GET" && call.path === `${SESSIONS_PATH}/current`;
  count("editor requests after previews", editor.api.slice(before.editor).filter((call) => !sessionRead(call)).length, 0);

  await frame.getByRole("combobox", { name: /^Variant/ }).selectOption({ label: "Control" });
  await expect(page.locator("h1")).toHaveText("Spring sale");
  await expect(page.getByRole("button", { name: "Add to cart" })).toHaveCount(1);
  await expect(page.locator("#help")).toHaveAttribute("href", "/help");
});

test("a list with a change the page's check refuses shows nothing of it, and says so", async ({ page, context, visualPackage }) => {
  const { frame } = await openEditor(page, context, visualPackage, [
    { op: "set_text", selector: "h1", text: "Should not show" },
    { op: "set_text", selector: "#buy", text: "x", label: "not a field" },
  ]);
  await expect(frame.getByText("The page did not show this change.")).toHaveCount(2);
  await expect(page.locator("h1")).toHaveText("Spring sale");
});

test("nothing is kept in the panel's storage after the exchange and one save", async ({ page, context, visualPackage }) => {
  await context.addInitScript((editor) => {
    if (location.origin !== editor) return;
    const used: string[] = [];
    (window as unknown as { __storageUsed: string[] }).__storageUsed = used;
    for (const name of ["getItem", "setItem", "removeItem", "key", "clear"] as const) {
      const original = Storage.prototype[name] as (...args: unknown[]) => unknown;
      Storage.prototype[name] = function (this: Storage, ...args: unknown[]) {
        used.push(`${name}:${String(args[0] ?? "")}`);
        return original.apply(this, args);
      } as never;
    }
  }, EDITOR);
  const { frame, saves } = await openEditor(page, context, visualPackage);
  await pickFromOutline(frame, "Heading 'Spring sale'");
  await frame.getByRole("button", { name: "Hide" }).click();
  await frame.getByRole("button", { name: "Save" }).click();
  await expect(frame.getByTestId("visual-editor-save-status")).toHaveText("All changes saved");
  count("saves", saves.length, 1);
  const used = await frame.evaluate(() => (window as unknown as { __storageUsed: string[] }).__storageUsed.slice());
  expect(used, "storage calls in the panel").toEqual([]);
  expect(await storesOf(frame), "the panel's stores").toEqual(EMPTY_STORES);
});

test.describe("accessibility", () => {
  async function noAxeIssues(page: Page, state: string): Promise<void> {
    const results = await new AxeBuilder({ page }).include([FRAME_SELECTOR, "main"]).analyze();
    const issues = results.violations.map((violation) => `${violation.id}: ${violation.nodes.map((node) => node.target.join(" ")).join(", ")}`);
    expect(issues, `axe issues in ${state}`).toEqual([]);
  }

  test("no axe issues in the step, with each action open, a change not found, and read-only", async ({ page, context, visualPackage }) => {
    const NOT_A_DRAFT = "This experiment is no longer a draft, so the visual editor cannot change it.";
    const { frame } = await openEditor(page, context, visualPackage, [{ op: "set_text", selector: "#gone", text: "x" }], {
      status: 400,
      body: { detail: NOT_A_DRAFT },
    });
    await expect(frame.getByText(/Not found on this page/)).toBeVisible();
    await noAxeIssues(page, "the step, a change not found");
    await pickFromOutline(frame, "Heading 'Spring sale'");
    for (const action of ["Edit text", "Style"]) {
      await frame.getByRole("button", { name: action }).click();
      await noAxeIssues(page, `${action} open`);
    }
    await pickFromOutline(frame, "Link 'Help'");
    await frame.getByRole("button", { name: "Change link" }).click();
    await noAxeIssues(page, "Change link open");
    // By role and name: getByLabel here, after the axe run above, fails in Playwright's Firefox build (159.0).
    await frame.getByRole("textbox", { name: "Link address", exact: true }).fill(`${SITE}/sale`);
    await frame.getByRole("button", { name: "Save" }).click();
    // The panel page also has Next's route announcer, an empty alert.
    await expect(frame.getByRole("alert").filter({ hasText: NOT_A_DRAFT })).toHaveText(NOT_A_DRAFT);
    await expect(frame.getByRole("button", { name: "Save" })).toBeDisabled();
    await noAxeIssues(page, "read-only");
  });

  test("a keyboard-only walk picks through the page outline, edits text and saves, ending on the save status", async ({
    page,
    context,
    visualPackage,
    browserName,
  }) => {
    // Safari moves focus to buttons and links with Option+Tab, unless the system's keyboard navigation setting is on.
    const TAB = browserName === "webkit" ? "Alt+Tab" : "Tab";
    const { frame, saves } = await openEditor(page, context, visualPackage);
    const focused = () => frame.evaluate(() => document.activeElement?.textContent ?? "");
    const focusedTestId = () => frame.evaluate(() => document.activeElement?.getAttribute("data-testid") ?? "");
    const label = () => frame.evaluate(() => (document.activeElement as HTMLInputElement | null)?.labels?.[0]?.textContent ?? "");
    const tabTo = async (done: () => Promise<boolean>, what: string) => {
      for (let i = 0; i < 40 && !(await done()); i += 1) await page.keyboard.press(TAB);
      expect(await done(), `focus reached ${what} by Tab`).toBe(true);
    };
    await frame.locator("main").focus().catch(() => undefined);
    await tabTo(async () => (await focused()) === "Page outline", "the page outline");
    await page.keyboard.press("Enter");
    await tabTo(async () => (await focused()) === "Heading 'Spring sale'", "the heading in the outline");
    await page.keyboard.press("Enter");
    await tabTo(async () => (await focused()) === "Edit text", "Edit text");
    await page.keyboard.press("Enter");
    await tabTo(async () => (await label()).startsWith("Text"), "the text field");
    await page.keyboard.press("ControlOrMeta+A");
    await page.keyboard.type("Free shipping");
    await page.keyboard.press("Enter");
    await expect(frame.getByTestId("visual-editor-save-status")).toHaveText("All changes saved");
    count("saves", saves.length, 1);
    expect(await focusedTestId(), "focus after saving").toBe("visual-editor-save-status");
  });
});
