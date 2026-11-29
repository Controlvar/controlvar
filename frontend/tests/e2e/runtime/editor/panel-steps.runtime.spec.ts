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
  SESSIONS_PATH,
  sessionState,
  SITE,
  siteSnippet,
  storesOf,
  TOKEN,
  type ApiAnswer,
  type ApiCall,
  type Editor,
} from "./panel";

/**
 * The visual editor's design steps with the real panel (#1545), the API
 * stubbed: Who can join, Split and Metrics each save their own part of the
 * design in one PATCH, for a click on Save or Enter in the last field and
 * for nothing else; the answer's version and variant ids are used next; a
 * design changed elsewhere shows the API's words with [Reload the editor];
 * a refusal makes the editor read-only; the messages through all five steps
 * are the contract's and carry none of the panel's values; nothing is kept
 * in the panel's storage; no step has an axe issue, and a keyboard-only walk
 * sets each step and saves it.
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

const DESIGN_PATH = `${SESSIONS_PATH}/current/experiment`;
/** A segment id must look like a UUID for a stored rule to open in the builder: this one ends in the canary's number. */
const SEGMENT = { id: "5e9ca000-0000-4000-8000-000000000041", name: "Canary segment 41", kind: "rules", rules_valid: true };
const GROUP = { id: "grp-canary-42", name: "Canary group" };
const OTHER_GROUP = { id: "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa", name: "Homepage tests" };
const METRIC = { id: "metric-canary-44", name: "Purchases", event_name: "buy", metric_type: "conversion", is_primary: true };
const QA = "qa-canary-45@example.test";
/** Values the panel holds that no message to the page may carry. */
const CANARIES = [SEGMENT.id, SEGMENT.name, GROUP.id, GROUP.name, METRIC.id, "7.3", QA, TOKEN];
const DESIGN_CHANGED =
  "This experiment's design changed in Controlvar after the editor loaded it, so this step was not saved. Reload the editor to see the change.";
const NOT_A_DRAFT = "This experiment is no longer a draft, so the visual editor cannot change it.";

/** The stored audience: visitors landing on /shop who are in the canary segment (named by the segments read). */
const LANDING = { attribute: "web_landing_path", operator: "starts_with", value: "/shop" };
const IN_SEGMENT = { attribute: "segment", operator: "in_segment", value: SEGMENT.id };
const STORED_RULES = { logical_operator: "AND", groups: [{ logical_operator: "AND", conditions: [LANDING, IN_SEGMENT] }] };

interface Design {
  round: number;
  targeting: unknown;
  allocations: { control: number; b: number };
  group: { id: string; name: string } | null;
  metrics: unknown[];
  goals: unknown[];
}

const etagOf = (round: number) => `${"e".repeat(60)}${String(round).padStart(4, "0")}`;
const idsOf = (round: number) => ({ control: `v-control-${round}`, b: `v-b-${round}` });

function experiment(d: Design): Record<string, unknown> {
  const state = sessionState([SITE]) as { experiment: Record<string, unknown> };
  const ids = idsOf(d.round);
  return {
    ...state.experiment,
    ...EXPERIMENT,
    pages: [{ match: "prefix", url: `${SITE}/` }],
    design_etag: etagOf(d.round),
    targeting_rules: d.targeting,
    mutual_exclusion_group: d.group,
    holdout: { percentage: 7.3 },
    metrics: d.metrics,
    goals: d.goals,
    qa_emails: [QA],
    capabilities: { balance_within: false, country: false },
    variants: [
      { id: ids.control, name: "Control", is_control: true, traffic_allocation: d.allocations.control, visual_changes: null },
      {
        id: ids.b,
        name: "Variant B",
        is_control: false,
        traffic_allocation: d.allocations.b,
        visual_changes: { version: 1, changes: [{ op: "set_text", selector: "h1", text: "Free shipping" }] },
      },
    ],
  };
}

function session(d: Design): Record<string, unknown> {
  return { ...sessionState([SITE]), expires_at: "2099-01-01T00:00:00Z", experiment: experiment(d) };
}

/** What a design save stores: its part of the design, a new version and new variant ids. */
function apply(d: Design, body: unknown): void {
  const sent = body as Record<string, unknown>;
  const ids = idsOf(d.round);
  d.round += 1;
  if ("targeting_rules" in sent) d.targeting = sent.targeting_rules;
  for (const variant of (sent.variants as { id: string; traffic_allocation: number }[] | undefined) ?? []) {
    if (variant.id === ids.control) d.allocations.control = variant.traffic_allocation;
    if (variant.id === ids.b) d.allocations.b = variant.traffic_allocation;
  }
  if ("mutual_exclusion_group_id" in sent) d.group = [GROUP, OTHER_GROUP].find((group) => group.id === sent.mutual_exclusion_group_id) ?? null;
  if (Array.isArray(sent.metrics)) d.metrics = sent.metrics;
  if (Array.isArray(sent.goals)) d.goals = sent.goals;
}

interface Opened {
  frame: Frame;
  editor: Editor;
  patches: ApiCall[];
  design: Design;
  ticket: string;
}

/** Opens the editor on SITE with the stored design; each design save answers `refuse(call, n)` when it gives one. */
async function openDesign(
  page: Page,
  context: BrowserContext,
  visualPackage: VisualPackage,
  refuse?: (call: ApiCall, n: number) => ApiAnswer | undefined,
): Promise<Opened> {
  await abortOthers(context);
  const design: Design = { round: 1, targeting: STORED_RULES, allocations: { control: 50, b: 50 }, group: GROUP, metrics: [METRIC], goals: [] };
  const patches: ApiCall[] = [];
  const editor = await routeEditor(context, {
    exchange: (): ApiAnswer => ({ status: 201, body: { ...session(design), token: TOKEN } }),
    current: (): ApiAnswer => ({ status: 200, body: session(design) }),
    save: (): ApiAnswer => ({ status: 200, body: session(design) }),
    segments: (): ApiAnswer => ({ status: 200, body: [SEGMENT] }),
    groups: (): ApiAnswer => ({ status: 200, body: [GROUP, OTHER_GROUP] }),
    design: (call): ApiAnswer => {
      patches.push(call);
      const refused = refuse?.(call, patches.length - 1);
      if (refused) return refused;
      apply(design, call.body);
      return { status: 200, body: session(design) };
    },
  });
  await routeSites(context, visualPackage, { [SITE]: { "/a/b": html(siteSnippet(SITE), BODY), "/a/c": html(siteSnippet(SITE), BODY) } });
  const ticket = newTicket();
  await page.goto(`${SITE}/a/b#controlvar-editor=${ticket}`, { waitUntil: "load" });
  const frame = await panelFrame(page);
  await panelOpened(frame);
  return { frame, editor, patches, design, ticket };
}

/** Fails naming the count, as `<name> <actual> != <expected>`. */
function count(name: string, actual: number, expected: number): void {
  expect(`${name} ${actual} != ${expected}`).toBe(`${name} ${expected} != ${expected}`);
}

const settle = (page: Page) => page.evaluate(() => new Promise((resolve) => setTimeout(resolve, 300)));

type StepId = "audience" | "split" | "metrics";
const STEP_NAMES: Record<StepId, string> = { audience: "Who can join", split: "Split", metrics: "Metrics" };

async function goTo(frame: Frame, name: string): Promise<void> {
  await frame
    .getByRole("navigation", { name: "Steps" })
    .getByRole("button", { name: new RegExp(`^\\d\\. ${name}$`) })
    .click();
  await expect(frame.getByRole("heading", { level: 3, name, exact: true })).toBeVisible();
}

const stepForm = (frame: Frame, step: StepId) => frame.locator(`form[aria-labelledby="visual-editor-${step}"]`);
const saved = (frame: Frame, step: StepId) => expect(frame.getByTestId(`visual-editor-${step}-status`)).toHaveText("All changes saved");
const landingValue = (frame: Frame) => frame.getByLabel(/condition 1 value$/);
const share = (frame: Frame, variant: string) => frame.getByLabel(`${variant}: share of visitors (%)`, { exact: true });
const metricName = (frame: Frame) => frame.getByLabel("Name", { exact: true });

/** Makes the step's form differ from what is saved, ending in its last text field; `n` makes each edit new. */
async function edit(frame: Frame, step: StepId, n: number) {
  if (step === "audience") {
    await landingValue(frame).fill(`/shop/${n}`);
    return landingValue(frame);
  }
  if (step === "split") {
    await share(frame, "Control").fill(String(50 - n));
    await share(frame, "Variant B").fill(String(50 + n));
    return share(frame, "Variant B");
  }
  await metricName(frame).fill(`Purchases ${n}`);
  return metricName(frame);
}

for (const step of ["audience", "split", "metrics"] as const) {
  test(`${STEP_NAMES[step]}: one PATCH for a click on Save and one for Enter in the last field, none for a form submitted without a click or a click made by script`, async ({
    page,
    context,
    visualPackage,
  }) => {
    const { frame, patches } = await openDesign(page, context, visualPackage);
    await goTo(frame, STEP_NAMES[step]);
    const writes = () => patches.length;

    const field = await edit(frame, step, 1);
    await field.press("Enter");
    await saved(frame, step);
    await settle(page);
    count("Enter", writes(), 1);

    await edit(frame, step, 2);
    await stepForm(frame, step).getByRole("button", { name: "Save", exact: true }).click();
    await saved(frame, step);
    await settle(page);
    count("Save", writes(), 2);

    await edit(frame, step, 3);
    await stepForm(frame, step).evaluate((form) => (form as HTMLFormElement).requestSubmit());
    await settle(page);
    count("requestSubmit", writes(), 2);

    await stepForm(frame, step).evaluate((form) => (form.querySelector('button[type="submit"]') as HTMLButtonElement).click());
    await settle(page);
    count("script click", writes(), 2);
    expect(patches.every((call) => call.path === DESIGN_PATH && call.method === "PATCH")).toBe(true);
  });
}

test("each step saves only its own part with the version it last read, and the answer's version and variant ids are used next", async ({
  page,
  context,
  visualPackage,
}) => {
  const { frame, patches } = await openDesign(page, context, visualPackage);
  await goTo(frame, "Who can join");
  await landingValue(frame).fill("/sale");
  await frame.getByRole("button", { name: "Save", exact: true }).click();
  await saved(frame, "audience");

  await goTo(frame, "Split");
  await share(frame, "Control").fill("40");
  await share(frame, "Variant B").fill("60");
  await frame.getByLabel("Exclusion group").selectOption({ label: OTHER_GROUP.name });
  await frame.getByRole("button", { name: "Save", exact: true }).click();
  await saved(frame, "split");

  await goTo(frame, "Metrics");
  await metricName(frame).fill("Orders");
  await frame.getByRole("button", { name: "Save", exact: true }).click();
  await saved(frame, "metrics");

  count("design saves", patches.length, 3);
  const [audience, split, metrics] = patches.map((call) => call.body as Record<string, unknown>);
  expect(Object.keys(audience).sort()).toEqual(["design_etag", "targeting_rules"]);
  expect(audience.design_etag).toBe(etagOf(1));
  expect(audience.targeting_rules).toEqual({
    ...STORED_RULES,
    groups: [{ ...STORED_RULES.groups[0], conditions: [{ ...LANDING, value: "/sale" }, IN_SEGMENT] }],
  });
  expect(Object.keys(split).sort()).toEqual(["design_etag", "mutual_exclusion_group_id", "variants"]);
  expect(split.design_etag).toBe(etagOf(2));
  expect(split.variants).toEqual([
    { id: idsOf(2).control, traffic_allocation: 40 },
    { id: idsOf(2).b, traffic_allocation: 60 },
  ]);
  expect(split.mutual_exclusion_group_id).toBe(OTHER_GROUP.id);
  expect(Object.keys(metrics).sort()).toEqual(["design_etag", "goals", "metrics"]);
  expect(metrics.design_etag).toBe(etagOf(3));
  expect(metrics.metrics).toHaveLength(1);
  expect((metrics.metrics as Record<string, unknown>[])[0]).toMatchObject({ name: "Orders", event_name: "buy", metric_type: "conversion", is_primary: true });
  expect(metrics.goals).toEqual([]);
});

test("a design changed elsewhere shows the API's words, and Reload the editor reads the design again without writing", async ({
  page,
  context,
  visualPackage,
}) => {
  const { frame, patches, editor, design } = await openDesign(page, context, visualPackage, (_call, n) =>
    n === 0 ? { status: 409, body: { detail: DESIGN_CHANGED } } : undefined,
  );
  await goTo(frame, "Split");
  await share(frame, "Control").fill("30");
  await share(frame, "Variant B").fill("70");
  await frame.getByRole("button", { name: "Save", exact: true }).click();
  const alert = frame.getByTestId("visual-editor-design-alert");
  await expect(alert).toContainText(DESIGN_CHANGED);
  await expect(alert).toBeFocused();
  // The design moved on in Controlvar meanwhile.
  design.round = 5;
  design.allocations = { control: 20, b: 80 };
  const reads = () => editor.api.filter((call) => call.method === "GET" && call.path === `${SESSIONS_PATH}/current`).length;
  const before = { reads: reads(), writes: patches.length };
  await frame.getByRole("button", { name: "Reload the editor" }).click();
  await expect(share(frame, "Control")).toHaveValue("20");
  await expect(share(frame, "Variant B")).toHaveValue("80");
  await settle(page);
  count("session reads after Reload", reads() - before.reads, 1);
  count("writes after Reload", patches.length - before.writes, 0);
  await expect(frame.getByTestId("visual-editor-design-alert")).toHaveCount(0);
});

test("a refused save shows the API's words and leaves every step read-only", async ({ page, context, visualPackage }) => {
  const { frame, patches } = await openDesign(page, context, visualPackage, () => ({ status: 400, body: { detail: NOT_A_DRAFT } }));
  await goTo(frame, "Split");
  await share(frame, "Control").fill("30");
  await share(frame, "Variant B").fill("70");
  await frame.getByRole("button", { name: "Save", exact: true }).click();
  await expect(frame.getByTestId("visual-editor-design-alert")).toContainText(NOT_A_DRAFT);
  await expect(frame.getByRole("button", { name: "Save", exact: true })).toBeDisabled();
  for (const name of ["Who can join", "Metrics"]) {
    await goTo(frame, name);
    await expect(frame.getByRole("button", { name: "Save", exact: true })).toBeDisabled();
  }
  await goTo(frame, "Who can join");
  await expect(landingValue(frame)).not.toBeEditable();
  count("writes", patches.length, 1);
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

/** Picks the page's "Add to cart" button by a click on the page. */
async function pickOnPage(page: Page, frame: Frame, button: string): Promise<void> {
  await frame.getByRole("button", { name: button }).click();
  await expect
    .poll(async () => {
      await page.hover("#buy");
      return page.evaluate(() => document.documentElement.querySelectorAll("controlvar-ui").length);
    })
    .toBe(1);
  await page.click("#buy");
}

test("through all five steps, every message both ways is a type the contract marks sent, with its keys, and none to the page carries the panel's values", async ({
  page,
  context,
  visualPackage,
}) => {
  await recordMessages(context);
  const { frame, patches, ticket, editor } = await openDesign(page, context, visualPackage);

  // 1. Page changes: a pick on the page, the outline, a change.
  await pickOnPage(page, frame, "Pick an element on the page");
  await frame.getByRole("button", { name: "Edit text" }).click();
  await frame.getByLabel("Text", { exact: true }).fill("Buy now");
  await frame.getByRole("button", { name: "Page outline" }).click();
  // Variant B's stored change shows on the page: the heading reads "Free shipping".
  await frame.getByRole("list", { name: "Elements on the page" }).getByRole("button", { name: "Heading 'Free shipping'" }).click();
  await page.evaluate(() => history.pushState({}, "", "/a/c"));
  await frame.getByRole("button", { name: "Save", exact: true }).click();
  await expect(frame.getByTestId("visual-editor-save-status")).toHaveText("All changes saved");

  // 2-4. Who can join, Split and Metrics, each saved.
  await goTo(frame, "Who can join");
  await landingValue(frame).fill("/sale");
  await frame.getByRole("button", { name: "Save", exact: true }).click();
  await saved(frame, "audience");
  await goTo(frame, "Split");
  await share(frame, "Control").fill("40");
  await share(frame, "Variant B").fill("60");
  await frame.getByRole("button", { name: "Save", exact: true }).click();
  await saved(frame, "split");
  await goTo(frame, "Metrics");
  await pickOnPage(page, frame, "Pick a click on the page");
  await frame.getByRole("button", { name: "Use this click" }).click();
  await frame.getByRole("button", { name: "Save", exact: true }).click();
  await saved(frame, "metrics");

  // 5. Start, then close.
  await goTo(frame, "Start");
  await expect(frame.getByTestId("visual-editor-start-summary")).toBeVisible();
  // Read before closing: the page removes the panel's frame on close.
  const fromPage = await messagesIn(frame);
  await frame.getByRole("button", { name: "Close the editor" }).click();
  await expect.poll(async () => (await messagesIn(page)).some((message) => message.type === "close")).toBe(true);

  // The panel loaded the values the canaries stand for: the segment and the groups were read.
  const reads = (path: string) => editor.api.filter((call) => call.method === "GET" && call.path === `${SESSIONS_PATH}/current/${path}`).length;
  expect(reads("segments"), "segments reads").toBeGreaterThan(0);
  expect(reads("exclusion-groups"), "exclusion group reads").toBeGreaterThan(0);
  const stepsSaved = patches.map((call) => Object.keys(call.body as object).filter((key) => key !== "design_etag").sort().join("+"));
  expect(stepsSaved, `steps saved ${JSON.stringify(stepsSaved)}`).toEqual(["targeting_rules", "variants", "goals+metrics"]);

  const toPage = await messagesIn(page);
  checkAgainst(toPage, CONTRACT.panel_to_page, "panel to page");
  const text = JSON.stringify(toPage);
  for (const canary of [...CANARIES, ticket]) expect(text.includes(canary), `a message to the page carries ${canary}`).toBe(false);
  checkAgainst(fromPage, CONTRACT.page_to_panel, "page to panel");
});

test("nothing is kept in the panel's storage after the exchange and a save of each step", async ({ page, context, visualPackage }) => {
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
  const { frame, patches } = await openDesign(page, context, visualPackage);
  for (const step of ["audience", "split", "metrics"] as const) {
    await goTo(frame, STEP_NAMES[step]);
    await edit(frame, step, 4);
    await frame.getByRole("button", { name: "Save", exact: true }).click();
    await saved(frame, step);
  }
  count("saves", patches.length, 3);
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

  test("no axe issues in Who can join, Split, Metrics with a pick and Start, after a design changed elsewhere and read-only", async ({
    page,
    context,
    visualPackage,
  }) => {
    const { frame } = await openDesign(page, context, visualPackage, (_call, n) =>
      n === 0 ? { status: 409, body: { detail: DESIGN_CHANGED } } : { status: 400, body: { detail: NOT_A_DRAFT } },
    );
    await goTo(frame, "Who can join");
    await noAxeIssues(page, "Who can join");
    await goTo(frame, "Split");
    await noAxeIssues(page, "Split");
    await goTo(frame, "Metrics");
    await pickOnPage(page, frame, "Pick a click on the page");
    await expect(frame.getByRole("button", { name: "Use this click" })).toBeVisible();
    await noAxeIssues(page, "Metrics with a pick");
    await goTo(frame, "Start");
    await noAxeIssues(page, "Start");
    await goTo(frame, "Split");
    await share(frame, "Control").fill("30");
    await share(frame, "Variant B").fill("70");
    await frame.getByRole("button", { name: "Save", exact: true }).click();
    await expect(frame.getByTestId("visual-editor-design-alert")).toContainText(DESIGN_CHANGED);
    await noAxeIssues(page, "a design changed elsewhere");
    await frame.getByRole("button", { name: "Reload the editor" }).click();
    await expect(frame.getByTestId("visual-editor-design-alert")).toHaveCount(0);
    await share(frame, "Control").fill("35");
    await share(frame, "Variant B").fill("65");
    await frame.getByRole("button", { name: "Save", exact: true }).click();
    await expect(frame.getByTestId("visual-editor-design-alert")).toContainText(NOT_A_DRAFT);
    await noAxeIssues(page, "read-only");
  });

  test("a keyboard-only walk sets Who can join and the split, picks a click goal through the page outline, and saves each, ending on each save status", async ({
    page,
    context,
    visualPackage,
    browserName,
  }) => {
    // Safari moves focus to buttons and links with Option+Tab, unless the system's keyboard navigation setting is on.
    const TAB = browserName === "webkit" ? "Alt+Tab" : "Tab";
    const BACK = browserName === "webkit" ? "Alt+Shift+Tab" : "Shift+Tab";
    const { frame, patches } = await openDesign(page, context, visualPackage);
    const focused = () => frame.evaluate(() => document.activeElement?.textContent ?? "");
    const focusedTestId = () => frame.evaluate(() => document.activeElement?.getAttribute("data-testid") ?? "");
    const focusedLabel = () =>
      frame.evaluate(() => {
        const element = document.activeElement as HTMLInputElement | null;
        return element?.getAttribute("aria-label") ?? element?.labels?.[0]?.textContent ?? "";
      });
    const tabTo = async (done: () => Promise<boolean>, what: string, key = TAB) => {
      for (let i = 0; i < 60 && !(await done()); i += 1) await page.keyboard.press(key);
      expect(await done(), `focus reached ${what} by ${key}`).toBe(true);
    };
    const typeOver = async (text: string) => {
      await page.keyboard.press("ControlOrMeta+A");
      await page.keyboard.type(text);
    };
    await frame.locator("main").focus().catch(() => undefined);

    await tabTo(async () => (await focused()) === "2. Who can join", "the Who can join step");
    await page.keyboard.press("Enter");
    await tabTo(async () => /condition 1 value$/.test(await focusedLabel()), "the landing page value");
    await typeOver("/sale");
    await page.keyboard.press("Enter");
    await saved(frame, "audience");
    expect(await focusedTestId(), "focus after saving Who can join").toBe("visual-editor-audience-status");

    await tabTo(async () => (await focused()) === "3. Split", "the Split step", BACK);
    await page.keyboard.press("Enter");
    await tabTo(async () => (await focusedLabel()).startsWith("Control: share"), "the control's share");
    await typeOver("40");
    await tabTo(async () => (await focusedLabel()).startsWith("Variant B: share"), "Variant B's share");
    await typeOver("60");
    await page.keyboard.press("Enter");
    await saved(frame, "split");
    expect(await focusedTestId(), "focus after saving the split").toBe("visual-editor-split-status");

    await tabTo(async () => (await focused()) === "4. Metrics", "the Metrics step", BACK);
    await page.keyboard.press("Enter");
    await tabTo(async () => (await focused()) === "Page outline", "the page outline");
    await page.keyboard.press("Enter");
    await tabTo(async () => (await focused()) === "Button 'Add to cart'", "the button in the outline");
    await page.keyboard.press("Enter");
    expect(await focused(), "focus after a keyboard pick").toBe("Use this click");
    await page.keyboard.press("Enter");
    await tabTo(async () => (await focused()) === "Save", "Save");
    await page.keyboard.press("Enter");
    await saved(frame, "metrics");
    expect(await focusedTestId(), "focus after saving the metrics").toBe("visual-editor-metrics-status");

    count("saves", patches.length, 3);
    const goals = (patches[2].body as { goals: { kind: string; selector: string }[] }).goals;
    expect(goals.map((goal) => [goal.kind, goal.selector])).toEqual([["click", "#buy"]]);
  });
});
