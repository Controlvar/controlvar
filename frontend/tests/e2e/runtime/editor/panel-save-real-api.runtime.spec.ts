import { randomBytes } from "node:crypto";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import type { APIRequestContext, BrowserContext, Frame, Page } from "@playwright/test";
import { API_URL, BASE_URL } from "../../env";
import { TEST_USERS } from "../../fixtures/auth.fixture";
import { expect, test, type VisualPackage } from "../runtime.fixture";
import { PICKER_PATH } from "./panel";

/**
 * The real panel's save against the real API (#1545), minting through it.
 * The panel is the dashboard's static export on its own origin (BASE_URL),
 * whose server passes /api on to the API; each request to that origin is
 * fetched from it with route.fetch. The site is http://localhost:3001 only;
 * every request to it is answered here, its /api passed on to the API, and
 * every other request is aborted.
 *
 * One test, one editor opening: one call to the claim route and one to the
 * exchange.
 */

const SITE = "http://localhost:3001";
const PANEL = BASE_URL;
const API_ORIGIN = new URL(API_URL).origin;
const OTHER = "http://127.0.0.1:4200";
const RUN = randomBytes(4).toString("hex");
const DEVELOPER = TEST_USERS.developer;
const CHANGES = /\/api\/v1\/visual-editor\/sessions\/current\/variants\/[^/]+\/changes$/;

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

/** A draft visual experiment whose one page is on SITE; variant B changes the heading. */
async function draft(): Promise<{ id: string; name: string; path: string }> {
  const path = `/editor-save-${RUN}`;
  const page = { match: "exact", url: `${SITE}${path}` };
  const name = `Panel save ${RUN}`;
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
<script src="/controlvar-visual.js" data-api-url="${SITE}" data-api-key="test-website-key" data-editor-origin="${PANEL}"></script>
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
    if (url.pathname === "/controlvar-visual.js") {
      await route.fulfill({ contentType: "text/javascript", body: visualPackage.classicScript });
      return;
    }
    if (url.pathname === PICKER_PATH) {
      await route.fulfill({
        contentType: "text/javascript",
        body: readFileSync(join(visualPackage.dir, "dist", "controlvar-visual-editor.js"), "utf8"),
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

test("the panel's save carries its own origin and is stored; the same save from another origin is refused", async ({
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
  // The preview shows B's stored change on the page.
  await expect(page.locator("#headline")).toHaveText("Hello");

  await frame.getByRole("button", { name: "Page outline" }).click();
  await frame.getByRole("list", { name: "Elements on the page" }).getByRole("button", { name: /^Heading / }).click();
  await frame.getByRole("button", { name: "Edit text" }).click();
  await frame.getByLabel("Text", { exact: true }).fill(`Saved ${RUN}`);
  const put = page.waitForResponse((response) => response.request().method() === "PUT" && CHANGES.test(response.url()));
  await frame.getByRole("button", { name: "Save", exact: true }).click();
  const response = await put;
  const headers = await response.request().allHeaders();
  expect(new URL(response.url()).origin, "precondition: the save is on the panel's origin").toBe(PANEL);
  expect(headers.origin, "the save's Origin").toBe(PANEL);
  expect(`PUT changes: ${response.status()} != 200`).toBe("PUT changes: 200 != 200");
  await expect(frame.getByTestId("visual-editor-save-status")).toHaveText("All changes saved");

  const read = await api.get(`/api/v1/experiments/${made.id}`, { headers: bearer });
  expect(read.status()).toBe(200);
  const variants = (await read.json()).variants as { name: string; visual_changes: { changes: { text?: string }[] } | null }[];
  const b = variants.find((variant) => variant.name === "B");
  expect(b?.visual_changes?.changes.map((change) => change.text)).toEqual([`Saved ${RUN}`]);

  // The same save, sent from another origin with the panel's own credentials: refused.
  const replay = await api.put(new URL(response.url()).pathname, {
    headers: { Authorization: headers.authorization, Origin: OTHER, "Content-Type": "application/json" },
    data: response.request().postDataJSON(),
  });
  expect(`PUT from ${OTHER}: ${replay.status()} != 403`).toBe(`PUT from ${OTHER}: 403 != 403`);

  const known = new Set([SITE, PANEL, API_ORIGIN]);
  const elsewhere = requests.filter((url) => !url.startsWith("data:") && !known.has(new URL(url).origin));
  expect(elsewhere, "requests to other origins").toEqual([]);
});
