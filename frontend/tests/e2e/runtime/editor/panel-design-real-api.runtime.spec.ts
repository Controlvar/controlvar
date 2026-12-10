import { randomBytes } from "node:crypto";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import type { APIRequestContext, BrowserContext, Frame, Page, Response } from "@playwright/test";
import { API_URL, BASE_URL } from "../../env";
import { TEST_USERS } from "../../fixtures/auth.fixture";
import { expect, test, type VisualPackage } from "../runtime.fixture";
import { PICKER_PATH } from "./panel";

/**
 * The real panel's design steps against the real API (#1545), minting
 * through it. The panel is the dashboard's static export on its own origin
 * (BASE_URL), whose server passes /api on to the API; each request to that
 * origin is fetched from it with route.fetch. The site is
 * http://localhost:3001 only; every request to it is answered here, its /api
 * passed on to the API, and every other request is aborted.
 *
 * One test, one editor opening: one call to the claim route and one to the
 * exchange. Who can join, Split and Metrics each save through the API, and
 * the experiment's own read shows each setting.
 */

const SITE = "http://localhost:3001";
const PANEL = BASE_URL;
const API_ORIGIN = new URL(API_URL).origin;
const OTHER = "http://127.0.0.1:4200";
const RUN = randomBytes(4).toString("hex");
const DEVELOPER = TEST_USERS.developer;
const DESIGN = /\/api\/v1\/visual-editor\/sessions\/current\/experiment$/;

let api: APIRequestContext;
let bearer: Record<string, string>;

test.beforeAll(async ({ playwright }) => {
  api = await playwright.request.newContext({ baseURL: API_URL });
  const signIn = await api.post("/api/v1/auth/token", {
    form: { username: DEVELOPER.username, password: DEVELOPER.password },
  });
  expect(signIn.status(), `sign in at ${API_URL}`).toBe(200);
  bearer = { Authorization: `Bearer ${(await signIn.json()).access_token}` };
});

test.afterAll(async () => {
  await api?.dispose();
});

/** A draft visual experiment whose one page is on SITE, open to everyone, split 50/50, with one metric. */
async function draft(): Promise<{ id: string; name: string; path: string }> {
  const path = `/editor-design-${RUN}`;
  const page = { match: "exact", url: `${SITE}${path}` };
  const name = `Panel design ${RUN}`;
  const created = await api.post("/api/v1/experiments/", {
    headers: bearer,
    data: {
      name,
      experiment_type: "a_b",
      visual_config: { version: 1, editor_url: page.url, pages: [page], goals: [] },
      variants: [
        { name: "Control", is_control: true, traffic_allocation: 50 },
        {
          name: "B",
          is_control: false,
          traffic_allocation: 50,
          visual_changes: { version: 1, changes: [{ op: "set_text", selector: "#headline", text: "Hello" }] },
        },
      ],
      metrics: [{ name: "Buy", event_name: `buy_${RUN}`, metric_type: "conversion", is_primary: true }],
    },
  });
  expect(created.status(), `create: ${await created.text()}`).toBe(201);
  return { id: (await created.json()).id, name, path };
}

const SITE_PAGE = `<!doctype html><html><head><meta charset="utf-8"><title>site</title>
<script src="/site.js" data-api-url="${SITE}" data-api-key="test-website-key" data-editor-origin="${PANEL}"></script>
</head><body><h1 id="headline">Original</h1></body></html>`;

/** The catch-all first (the panel's origin from its server, the rest aborted), then SITE. */
async function route(page: Page, context: BrowserContext, visualPackage: VisualPackage, path: string): Promise<string[]> {
  const requests: string[] = [];
  page.on("request", (request) => requests.push(request.url()));
  await context.route("**/*", async (route) => {
    if (new URL(route.request().url()).origin === PANEL) {
      await route.fulfill({ response: await route.fetch() });
      return;
    }
    await route.abort();
  });
  await context.route(`${SITE}/**`, async (route) => {
    const url = new URL(route.request().url());
    if (url.pathname.startsWith("/api/")) {
      await route.fulfill({ response: await route.fetch({ url: `${API_URL}${url.pathname}${url.search}` }) });
      return;
    }
    // The packed visual script; the picker file is fetched beside it.
    if (url.pathname === "/site.js") {
      await route.fulfill({ contentType: "text/javascript", body: visualPackage.classicScript });
      return;
    }
    if (url.pathname === PICKER_PATH) {
      await route.fulfill({
        contentType: "text/javascript",
        body: readFileSync(join(visualPackage.dir, "dist", PICKER_PATH.slice(1)), "utf8"),
      });
      return;
    }
    await route.fulfill(url.pathname === path ? { contentType: "text/html", body: SITE_PAGE } : { status: 404, contentType: "text/plain", body: "not found" });
  });
  return requests;
}

async function panelFrame(page: Page): Promise<Frame> {
  const url = `${PANEL}/visual-editor/panel`;
  await expect.poll(() => page.frames().some((frame) => frame.url() === url), { message: "a frame showing the panel" }).toBe(true);
  const frame = page.frames().find((candidate) => candidate.url() === url) as Frame;
  await frame.waitForLoadState("load");
  return frame;
}

async function goTo(frame: Frame, name: string): Promise<void> {
  await frame
    .getByRole("navigation", { name: "Steps" })
    .getByRole("button", { name: new RegExp(`^\\d\\. ${name}$`) })
    .click();
  await expect(frame.getByRole("heading", { level: 3, name, exact: true })).toBeVisible();
}

/** Clicks the step's Save and returns the PATCH's answer, after checking it went to the panel's origin with its Origin. */
async function save(page: Page, frame: Frame, step: string): Promise<Response> {
  const patch = page.waitForResponse((response) => response.request().method() === "PATCH" && DESIGN.test(response.url()));
  await frame.getByRole("button", { name: "Save", exact: true }).click();
  const response = await patch;
  const headers = await response.request().allHeaders();
  expect(new URL(response.url()).origin, `precondition: ${step}'s save is on the panel's origin`).toBe(PANEL);
  expect(headers.origin, `${step}'s save's Origin`).toBe(PANEL);
  expect(`PATCH ${step}: ${response.status()} != 200`).toBe(`PATCH ${step}: 200 != 200`);
  await expect(frame.getByTestId(`visual-editor-${step}-status`)).toHaveText("All changes saved");
  return response;
}

test("each design step's save carries the panel's origin and is stored; the same save from another origin is refused", async ({
  page,
  context,
  visualPackage,
}) => {
  const made = await draft();
  const requests = await route(page, context, visualPackage, made.path);
  const minted = await api.post(`/api/v1/experiments/${made.id}/visual/editor-tickets`, { headers: { ...bearer, Origin: PANEL } });
  expect(minted.status(), `mint: ${await minted.text()}`).toBe(201);
  await page.goto((await minted.json()).open_url, { waitUntil: "load" });
  const frame = await panelFrame(page);
  await expect(frame.getByRole("heading", { name: `Editing: ${made.name}` })).toBeVisible();

  await goTo(frame, "Who can join");
  await frame.getByTestId("add-group").first().click();
  await frame.getByLabel(/condition 1 detail$/).selectOption("web_device");
  await frame.getByLabel(/condition 1 value$/).selectOption("phone");
  await save(page, frame, "audience");

  await goTo(frame, "Split");
  await frame.getByLabel("Control: share of visitors (%)", { exact: true }).fill("40");
  await frame.getByLabel("B: share of visitors (%)", { exact: true }).fill("60");
  await save(page, frame, "split");

  await goTo(frame, "Metrics");
  await frame.getByLabel("Name", { exact: true }).fill(`Buys ${RUN}`);
  const last = await save(page, frame, "metrics");

  const read = await api.get(`/api/v1/experiments/${made.id}`, { headers: bearer });
  expect(read.status()).toBe(200);
  const stored = (await read.json()) as {
    targeting_rules: { groups: { conditions: { attribute: string; operator: string; value: unknown }[] }[] };
    variants: { name: string; traffic_allocation: number }[];
    metrics: { name: string; event_name: string }[];
  };
  expect(stored.targeting_rules.groups.flatMap((group) => group.conditions).map((c) => [c.attribute, c.operator, c.value])).toEqual([
    ["web_device", "equals", "phone"],
  ]);
  expect(Object.fromEntries(stored.variants.map((variant) => [variant.name, variant.traffic_allocation]))).toEqual({ Control: 40, B: 60 });
  expect(stored.metrics.map((metric) => [metric.name, metric.event_name])).toEqual([[`Buys ${RUN}`, `buy_${RUN}`]]);

  // The same save, sent from another origin with the panel's own credentials: refused.
  const headers = await last.request().allHeaders();
  const replay = await api.patch(new URL(last.url()).pathname, {
    headers: { Authorization: headers.authorization, Origin: OTHER, "Content-Type": "application/json" },
    data: last.request().postDataJSON(),
  });
  expect(`PATCH from ${OTHER}: ${replay.status()} != 403`).toBe(`PATCH from ${OTHER}: 403 != 403`);

  const known = new Set([SITE, PANEL, API_ORIGIN]);
  const elsewhere = requests.filter((url) => !url.startsWith("data:") && !known.has(new URL(url).origin));
  expect(elsewhere, "requests to other origins").toEqual([]);
});
