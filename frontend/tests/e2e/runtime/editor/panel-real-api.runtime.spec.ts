import { randomBytes } from "node:crypto";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import type { APIRequestContext, BrowserContext, Frame, Page, Request, Response } from "@playwright/test";
import { API_URL, BASE_URL } from "../../env";
import { TEST_USERS } from "../../fixtures/auth.fixture";
import { expect, test, type VisualPackage } from "../runtime.fixture";
import { PICKER_PATH } from "./panel";

/**
 * The real panel against the real API (#1545), minting through it. The
 * panel is the dashboard's static export on its own origin (BASE_URL), whose
 * server passes /api on to the API; each request to that origin is fetched
 * from it with route.fetch. The site is http://localhost:3001 only, an origin
 * the API accepts for a page; every request to it is answered here, its /api
 * passed on to the API one at a time in the order the page sent them. Two
 * pages on other origins are answered here too, and every other request is
 * aborted.
 *
 * Each test makes its own draft. The file makes 4 calls to the claim route
 * and 4 to the exchange, so that the three browsers' runs of it, one after
 * another, stay within those routes' limit.
 */

const SITE = "http://localhost:3001";
const PANEL = BASE_URL;
const API_ORIGIN = new URL(API_URL).origin;
const SESSIONS = "/api/v1/visual-editor/sessions";
const CLAIM = "/api/v1/visual-editor/tickets/claim";
const OTHER_HTTP = "http://127.0.0.1:4200";
const OTHER_HTTPS = "https://127.0.0.1:3484";
const RUN = randomBytes(4).toString("hex");
const DEVELOPER = TEST_USERS.developer;
/** The API's text when the page is not on one of the experiment's sites. */
const SITE_NOT_LISTED =
  "The visual editor opens only on the experiment's own sites. Open it again from the experiment's page in Controlvar.";

let api: APIRequestContext;
let bearer: Record<string, string>;

test.describe.configure({ mode: "serial" });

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

interface Draft {
  id: string;
  name: string;
  path: string;
}

/** A draft visual experiment whose one page is on SITE. */
async function draft(arm: string): Promise<Draft> {
  const path = `/editor-${RUN}/${arm}`;
  const page = { match: "exact", url: `${SITE}${path}` };
  const name = `Panel ${arm} ${RUN}`;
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
  expect(created.status(), `create ${arm}: ${await created.text()}`).toBe(201);
  return { id: (await created.json()).id, name, path };
}

/** An editor link for the draft, minted from the dashboard's origin. */
async function mint(made: Draft): Promise<{ url: string; ticket: string }> {
  const minted = await api.post(`/api/v1/experiments/${made.id}/visual/editor-tickets`, {
    headers: { ...bearer, Origin: PANEL },
  });
  expect(minted.status(), `mint: ${await minted.text()}`).toBe(201);
  const url: string = (await minted.json()).open_url;
  const marker = "#controlvar-editor=";
  return { url, ticket: url.slice(url.indexOf(marker) + marker.length) };
}

function sitePage(head = ""): string {
  return `<!doctype html><html><head><meta charset="utf-8"><title>site</title>
<script src="/controlvar-visual.js" data-api-url="${SITE}" data-api-key="test-website-key" data-editor-origin="${PANEL}"></script>
${head}</head><body><h1 id="headline">Original</h1></body></html>`;
}

interface Forwarded {
  path: string;
  status: number;
  body: Record<string, unknown> | null;
}

interface Routed {
  forwarded: Forwarded[];
  claims(): Forwarded[];
  /** Every request the browser made, by URL. */
  requests: string[];
}

interface RouteOptions {
  /** Pages on other origins: origin → path → HTML. */
  others?: Record<string, Record<string, string>>;
  /** Another origin for the panel, answered from PANEL's server as PANEL. */
  panelAlias?: string;
  /** The second and later claims to reach SITE wait for this before they go on to the API. */
  holdLaterClaims?: Promise<void>;
}

/**
 * The catch-all first (it fetches the panel's origin from its server and
 * aborts the rest), then SITE, then the other pages, then the panel alias.
 */
async function route(
  page: Page,
  context: BrowserContext,
  visualPackage: VisualPackage,
  pages: Record<string, string>,
  options: RouteOptions = {},
): Promise<Routed> {
  const forwarded: Forwarded[] = [];
  const requests: string[] = [];
  page.on("request", (request) => requests.push(request.url()));
  await context.route("**/*", async (route) => {
    if (new URL(route.request().url()).origin === PANEL) {
      await route.fulfill({ response: await route.fetch() });
      return;
    }
    await route.abort();
  });
  let queue: Promise<void> = Promise.resolve();
  let claimsSeen = 0;
  await context.route(`${SITE}/**`, async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    if (url.pathname.startsWith("/api/")) {
      const nth = url.pathname === CLAIM ? (claimsSeen += 1) : 0;
      const turn = queue.then(async () => {
        if (nth > 1 && options.holdLaterClaims) await options.holdLaterClaims;
        const response = await route.fetch({ url: `${API_URL}${url.pathname}${url.search}` });
        let body: Record<string, unknown> | null = null;
        try {
          body = request.postDataJSON();
        } catch {
          body = null;
        }
        forwarded.push({ path: url.pathname, status: response.status(), body });
        await route.fulfill({ response });
      });
      queue = turn.catch(() => undefined);
      await turn;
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
    const html = pages[url.pathname];
    await route.fulfill(
      html !== undefined ? { contentType: "text/html", body: html } : { status: 404, contentType: "text/plain", body: "not found" },
    );
  });
  for (const [origin, byPath] of Object.entries(options.others ?? {})) {
    await context.route(`${origin}/**`, async (route) => {
      const html = byPath[new URL(route.request().url()).pathname];
      await route.fulfill(
        html !== undefined ? { contentType: "text/html", body: html } : { status: 404, contentType: "text/plain", body: "not found" },
      );
    });
  }
  const alias = options.panelAlias;
  if (alias !== undefined) {
    // The alias stands for PANEL: its requests reach PANEL's server, and the
    // API, with PANEL's origin.
    await context.route(`${alias}/**`, async (route) => {
      const url = new URL(route.request().url());
      const headers = route.request().headers();
      if (headers.origin !== undefined) headers.origin = PANEL;
      const response = await route.fetch({ url: `${PANEL}${url.pathname}${url.search}`, headers });
      await route.fulfill({ response });
    });
  }
  return { forwarded, requests, claims: () => forwarded.filter((call) => call.path === CLAIM) };
}

/** No request went anywhere but the origins this file answers. */
function onlyKnownOrigins(routed: Routed, extra: string[] = []): void {
  const known = new Set([SITE, PANEL, API_ORIGIN, ...extra]);
  const elsewhere = routed.requests.filter((url) => !url.startsWith("data:") && !known.has(new URL(url).origin));
  expect(elsewhere, "requests to other origins").toEqual([]);
}

async function panelFrame(page: Page, origin = PANEL): Promise<Frame> {
  const url = `${origin}/visual-editor/panel`;
  await expect.poll(() => page.frames().some((frame) => frame.url() === url), { message: "a frame showing the panel" }).toBe(true);
  const frame = page.frames().find((candidate) => candidate.url() === url) as Frame;
  await frame.waitForLoadState("load");
  return frame;
}

/** Each response of `method` to `path` on `origin`, as the browser saw it. */
function responses(page: Page, method: string, origin: string, path: string): Response[] {
  const seen: Response[] = [];
  page.on("response", (response) => {
    const request = response.request();
    if (request.method() === method && request.url() === `${origin}${path}`) seen.push(response);
  });
  return seen;
}

/**
 * A later inline script on the page: it reads the link's value from two of
 * the browser's records of the page's address and sends it at once to the
 * claim route with a claim of its own.
 */
const LATER_SCRIPT = `<script>
(function () {
  var pattern = /#controlvar-editor=([A-Za-z0-9_-]{43})$/;
  var entry = performance.getEntriesByType("navigation")[0];
  var nav = window.navigation;
  var values = [entry ? entry.name : "", nav && nav.activation && nav.activation.entry ? nav.activation.entry.url : ""];
  var found = null;
  for (var i = 0; i < values.length && !found; i++) found = pattern.exec(values[i] || "");
  window.__laterRead = found ? found[1] : null;
  if (!found) return;
  var bytes = new Uint8Array(32);
  crypto.getRandomValues(bytes);
  var text = "";
  for (var j = 0; j < bytes.length; j++) text += String.fromCharCode(bytes[j]);
  var claim = btoa(text).replace(/\\+/g, "-").replace(/\\//g, "_").replace(/=+$/, "");
  window.__laterClaim = claim;
  fetch("/api/v1/visual-editor/tickets/claim", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ ticket: found[1], claim: claim })
  });
})();
</script>`;

test("a later script sends the link's value with a claim of its own: one claim gets 201, and the panel's session, read on its own origin without an Origin header, ends", async ({
  page,
  context,
  visualPackage,
}) => {
  const made = await draft("later");
  let release: () => void = () => undefined;
  const held = new Promise<void>((resolve) => (release = resolve));
  const routed = await route(page, context, visualPackage, { [made.path]: sitePage(LATER_SCRIPT) }, { holdLaterClaims: held });
  const { url, ticket } = await mint(made);
  // Every request for the session read, whatever its method or origin.
  const reads: Request[] = [];
  page.on("request", (request) => {
    if (request.url().endsWith(`${SESSIONS}/current`)) reads.push(request);
  });
  await page.goto(url, { waitUntil: "load" });
  const later = await page.evaluate(() => {
    const own = window as unknown as { __laterRead: string | null; __laterClaim?: string };
    return { read: own.__laterRead, claim: own.__laterClaim ?? null };
  });
  expect(later.read, "precondition: the later script read the value").toBe(ticket);

  // The first claim to reach the site goes on at once; the later one waits until the panel has opened.
  await expect.poll(() => routed.claims().length, { message: "the first claim answered" }).toBe(1);
  const [first] = routed.claims();
  if (first.body?.claim === later.claim) expect(`later script's claim ${first.status} != 409`).toBe("later script's claim 409 != 409");
  expect(first.status, "the page's own claim").toBe(201);

  const frame = await panelFrame(page);
  await expect(frame.getByRole("heading", { name: `Editing: ${made.name}` })).toBeVisible();
  await frame.evaluate(() => window.dispatchEvent(new Event("focus")));
  await expect.poll(() => reads.length, { message: "the panel read its session" }).toBe(1);
  const headers = await reads[0].allHeaders();
  expect(headers.origin ?? null, `precondition: the session read carried origin ${headers.origin}`).toBeNull();
  expect(reads[0].method(), "precondition: the session read is a GET").toBe("GET");
  expect(new URL(reads[0].url()).origin, "precondition: the read is on the panel's origin").toBe(PANEL);
  const open = (await reads[0].response())?.status();
  expect(`GET current: ${open} != 200`).toBe("GET current: 200 != 200");

  release();
  await expect.poll(() => routed.claims().length, { message: "the later claim answered" }).toBe(2);
  const second = routed.claims()[1];
  expect(second.body?.claim, "the second claim is the later script's").toBe(later.claim);
  expect(`later script's claim ${second.status} != 409`).toBe("later script's claim 409 != 409");
  await frame.evaluate(() => window.dispatchEvent(new Event("focus")));
  await expect.poll(() => reads.length, { message: "the panel read its session again" }).toBe(2);
  const after = (await reads[1].response())?.status();
  expect(`the panel's session ${after} != 401`).toBe("the panel's session 401 != 401");
  await expect(frame.getByRole("heading", { name: "The visual editor closed" })).toBeVisible();
  onlyKnownOrigins(routed);
});

for (const arm of [
  { name: "http", parent: OTHER_HTTP, checkClaimAgain: true },
  { name: "https", parent: OTHER_HTTPS, checkClaimAgain: false },
]) {
  test(`a page on another origin (${arm.name}) hands the real panel a valid claim: 403${arm.checkClaimAgain ? ", and the claim stays used" : ""}`, async ({
    page,
    context,
    visualPackage,
    browserName,
  }) => {
    const made = await draft(`other-${arm.name}`);
    const { ticket } = await mint(made);
    const claim = randomBytes(32).toString("base64url");
    const claimed = await api.post(CLAIM, { headers: { Origin: SITE }, data: { ticket, claim } });
    expect(claimed.status(), `the claim: ${await claimed.text()}`).toBe(201);
    // WebKit loads no http frame inside an https page: there the panel is on an https origin too.
    const panelOrigin = arm.name === "https" && browserName === "webkit" ? PANEL.replace(/^http:/, "https:") : PANEL;
    const parentPage = `<!doctype html><html><head><meta charset="utf-8"><title>other</title></head><body>
<iframe title="the panel" src="${panelOrigin}/visual-editor/panel"></iframe>
<script>
addEventListener("message", function (event) {
  if (event.origin !== ${JSON.stringify(panelOrigin)} || !event.data || event.data.type !== "hello") return;
  event.source.postMessage({ cv: 1, type: "claim", claim: ${JSON.stringify(claim)} }, ${JSON.stringify(panelOrigin)});
});
</script></body></html>`;
    const routed = await route(page, context, visualPackage, {}, {
      others: { [arm.parent]: { "/page": parentPage } },
      panelAlias: panelOrigin === PANEL ? undefined : panelOrigin,
    });
    const exchanges = responses(page, "POST", panelOrigin, SESSIONS);
    await page.goto(`${arm.parent}/page`, { waitUntil: "load" });
    const frame = await panelFrame(page, panelOrigin);
    await expect.poll(() => exchanges.length, { message: "the panel's exchange" }).toBe(1);
    expect(`exchange ${exchanges[0].status()} != 403`).toBe("exchange 403 != 403");
    const refusal = (await exchanges[0].json()) as { detail?: unknown };
    expect(refusal.detail, "the refusal's reason").toBe(SITE_NOT_LISTED);
    await expect(frame.getByRole("heading", { name: "The visual editor closed" })).toBeVisible();
    if (arm.checkClaimAgain) {
      const again = await api.post(SESSIONS, { headers: { Origin: PANEL }, data: { claim, page_origin: SITE } });
      expect(again.status(), `claim reusable: ${again.status()}`).not.toBe(201);
    }
    onlyKnownOrigins(routed, [arm.parent, panelOrigin]);
  });
}
