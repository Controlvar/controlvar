import { execFileSync } from "node:child_process";
import { existsSync, mkdtempSync, readFileSync, rmSync, statSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, normalize, sep } from "node:path";
import type { BrowserContext, Frame, Page } from "@playwright/test";
import { contentType, EDITOR, html, SECOND, SITE } from "../editor";
import { expect, type VisualPackage } from "../runtime.fixture";

/**
 * The visual editor's real panel for the page-runtime specs (#1545): the
 * dashboard's static build (frontend/out, from `npm run build`) served on
 * EDITOR by `context.route`, with the headers nginx.conf gives the panel's
 * location in the template frontend/scripts/panel-csp.mjs writes for that
 * build (its script hash included; `${CSP_CONNECT_SRC}` filled with
 * docker-entrypoint.sh's default). The API on EDITOR is a stub. Every other
 * origin is aborted.
 */

export const FRONTEND = join(__dirname, "..", "..", "..", "..");
const BUILD = join(FRONTEND, "out");
export const PANEL_PATH = "/visual-editor/panel";
export const PANEL_URL = `${EDITOR}${PANEL_PATH}`;
/** A page on another site than SITE, for the cross-site rows. */
export const CROSS = "http://127.0.0.1:4100";
export const SESSIONS_PATH = "/api/v1/visual-editor/sessions";
export const CLAIM_PATH = "/api/v1/visual-editor/tickets/claim";
export const TOKEN = `tok_${"T".repeat(44)}`;
export const EXPERIMENT = { id: "0d9c2b8e-7f3a-4c5b-9a1e-2f6d8c4b3a10", name: "Homepage headline" };

export interface PanelBuild {
  /** The panel location's response headers, as nginx would send them. */
  headers: Record<string, string>;
  /** The panel page's HTML. */
  page: string;
}

/** The value docker-entrypoint.sh gives CSP_CONNECT_SRC when none is set. */
function defaultConnectSrc(): string {
  const entrypoint = readFileSync(join(FRONTEND, "docker-entrypoint.sh"), "utf8");
  const found = entrypoint.match(/^: "\$\{CSP_CONNECT_SRC:=(.+)\}"$/m);
  if (!found) throw new Error("docker-entrypoint.sh: no CSP_CONNECT_SRC default");
  return found[1];
}

/** The `add_header` lines of `location = /visual-editor/panel` in a written template. */
function panelHeaders(template: string): Record<string, string> {
  const lines = template.split("\n");
  const open = lines.findIndex((line) => /^\s*location\s*=\s*\/visual-editor\/panel\s*\{\s*$/.test(line));
  if (open < 0) throw new Error("the template has no panel location");
  const headers: Record<string, string> = {};
  for (let i = open + 1; i < lines.length && !/^\s*\}\s*$/.test(lines[i]); i += 1) {
    const found = lines[i].match(/^\s*add_header\s+(\S+)\s+"(.*)"\s+always;\s*$/);
    if (found) headers[found[1]] = found[2];
  }
  return headers;
}

let cached: PanelBuild | null = null;

/** The built panel and its headers; the hash comes from running frontend/scripts/panel-csp.mjs on the build. */
export function panelBuild(): PanelBuild {
  if (cached !== null) return cached;
  const page = join(BUILD, "visual-editor", "panel.html");
  if (!existsSync(page)) {
    throw new Error(`${page} does not exist: build the dashboard first (from frontend/: NEXT_PUBLIC_API_URL= npm run build)`);
  }
  const dir = mkdtempSync(join(tmpdir(), "panel-csp-"));
  try {
    const out = join(dir, "default.conf.template");
    execFileSync(process.execPath, [join(FRONTEND, "scripts", "panel-csp.mjs"), "--out", out], { stdio: "pipe" });
    const headers = panelHeaders(readFileSync(out, "utf8"));
    const connect = defaultConnectSrc();
    for (const name of Object.keys(headers)) headers[name] = headers[name].split("${CSP_CONNECT_SRC}").join(connect);
    if (Object.values(headers).some((value) => value.includes("${"))) throw new Error("an unfilled variable in the panel headers");
    cached = { headers, page: readFileSync(page, "utf8") };
    return cached;
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
}

/** A file of the build by the path it is served at, or null; never outside the build. */
function builtFile(pathname: string): Buffer | null {
  if (!pathname.startsWith("/_next/")) return null;
  const path = normalize(join(BUILD, decodeURIComponent(pathname)));
  if (!path.startsWith(BUILD + sep) || !existsSync(path) || !statSync(path).isFile()) return null;
  return readFileSync(path);
}

export interface ApiCall {
  url: string;
  path: string;
  method: string;
  headers: Record<string, string>;
  body: unknown;
}

export interface ApiAnswer {
  status: number;
  body?: unknown;
}

export interface Editor {
  /** Every request to EDITOR/api/, in arrival order. */
  api: ApiCall[];
  /** Calls to the session routes (the exchange and everything under it). */
  sessionCalls(): ApiCall[];
  exchanges(): ApiCall[];
  /** Request headers of each request for the panel page. */
  panelRequests: Record<string, string>[];
  /** Every request to EDITOR: url, headers and body as text. */
  requests: string[];
}

export interface EditorOptions {
  /** Answers the exchange; the default opens a session on SITE and CROSS. */
  exchange?: (call: ApiCall) => ApiAnswer;
  /** Answers GET …/sessions/current; the default is the session. */
  current?: (call: ApiCall) => ApiAnswer;
  /** Answers PUT …/sessions/current/variants/{id}/changes; without it, 404 as for any other path. */
  save?: (call: ApiCall) => ApiAnswer;
  /** Answers PATCH …/sessions/current/experiment (a design step's save); without it, 404. */
  design?: (call: ApiCall) => ApiAnswer;
  /** Answers GET …/sessions/current/segments; without it, 404. */
  segments?: (call: ApiCall) => ApiAnswer;
  /** Answers GET …/sessions/current/exclusion-groups; without it, 404. */
  groups?: (call: ApiCall) => ApiAnswer;
  /** Other pages on EDITOR, by path. */
  pages?: Record<string, string>;
  /** Changes the panel page's HTML before it is served (for a test that plants a change). */
  servePage?: (page: string) => string;
}

export function sessionState(siteOrigins: string[] = [SITE, CROSS]): Record<string, unknown> {
  return {
    expires_at: "2026-11-27T22:00:00Z",
    site_origins: siteOrigins,
    experiment: { ...EXPERIMENT, key: "homepage-headline", pages: [], variants: [], metrics: [], goals: [] },
  };
}

async function callOf(request: import("@playwright/test").Request): Promise<ApiCall> {
  let body: unknown = request.postData();
  try {
    body = request.postDataJSON();
  } catch {
    // not JSON: kept as text
  }
  const url = new URL(request.url());
  return { url: request.url(), path: url.pathname, method: request.method(), headers: await request.allHeaders(), body };
}

/** Aborts every request no later route answers. Registered first, so every other route takes precedence. */
export async function abortOthers(context: BrowserContext): Promise<string[]> {
  const aborted: string[] = [];
  await context.route("**/*", async (route) => {
    aborted.push(route.request().url());
    await route.abort();
  });
  return aborted;
}

/** The real panel and the stub API on EDITOR. */
export async function routeEditor(context: BrowserContext, options: EditorOptions = {}): Promise<Editor> {
  const build = panelBuild();
  const api: ApiCall[] = [];
  const panelRequests: Record<string, string>[] = [];
  const requests: string[] = [];
  await context.route(`${EDITOR}/**`, async (route) => {
    const request = route.request();
    const headers = await request.allHeaders();
    requests.push(`${request.url()}\n${JSON.stringify(headers)}\n${request.postData() ?? ""}`);
    const { pathname } = new URL(request.url());
    if (pathname.startsWith("/api/")) {
      const call = await callOf(request);
      api.push(call);
      let answer: ApiAnswer = { status: 404, body: { detail: "Not Found" } };
      if (call.method === "POST" && pathname === SESSIONS_PATH) {
        answer = options.exchange ? options.exchange(call) : { status: 201, body: { ...sessionState(), token: TOKEN } };
      } else if (call.method === "GET" && pathname === `${SESSIONS_PATH}/current`) {
        answer = options.current ? options.current(call) : { status: 200, body: sessionState() };
      } else if (call.method === "PUT" && options.save && /^\/api\/v1\/visual-editor\/sessions\/current\/variants\/[^/]+\/changes$/.test(pathname)) {
        answer = options.save(call);
      } else if (call.method === "PATCH" && options.design && pathname === `${SESSIONS_PATH}/current/experiment`) {
        answer = options.design(call);
      } else if (call.method === "GET" && options.segments && pathname === `${SESSIONS_PATH}/current/segments`) {
        answer = options.segments(call);
      } else if (call.method === "GET" && options.groups && pathname === `${SESSIONS_PATH}/current/exclusion-groups`) {
        answer = options.groups(call);
      }
      await route.fulfill({
        status: answer.status,
        contentType: "application/json",
        headers: { "Cache-Control": "no-store" },
        body: JSON.stringify(answer.body ?? {}),
      });
      return;
    }
    if (pathname === PANEL_PATH) {
      panelRequests.push(headers);
      const page = options.servePage ? options.servePage(build.page) : build.page;
      await route.fulfill({ contentType: contentType(".html"), headers: build.headers, body: page });
      return;
    }
    const page = options.pages?.[pathname];
    if (page !== undefined) {
      await route.fulfill({ contentType: contentType(".html"), body: page });
      return;
    }
    const file = builtFile(pathname);
    if (file !== null) {
      await route.fulfill({ contentType: contentType(pathname), body: file });
      return;
    }
    await route.fulfill({ status: 404, contentType: "text/plain", body: "not found" });
  });
  const isSession = (call: ApiCall) => call.path === SESSIONS_PATH || call.path.startsWith(`${SESSIONS_PATH}/`);
  return {
    api,
    panelRequests,
    requests,
    sessionCalls: () => api.filter(isSession),
    exchanges: () => api.filter((call) => call.method === "POST" && call.path === SESSIONS_PATH),
  };
}

export interface Sites {
  /** Every request to a site's /api/, in arrival order. */
  api: ApiCall[];
  claims(): ApiCall[];
  /** Every request for the visual editor's picker file, by URL. */
  pickerFiles: string[];
}

/** The packed picker file, dist/controlvar-visual-editor.js, served beside the visual script. */
export const PICKER_PATH = "/controlvar-visual-editor.js";

function pickerScript(visualPackage: VisualPackage): string {
  return readFileSync(join(visualPackage.dir, "dist", "controlvar-visual-editor.js"), "utf8");
}

/**
 * Site pages, by origin and path, with the packed script at /controlvar-visual.js,
 * the packed picker file beside it, and a claim route that answers 201.
 */
export async function routeSites(
  context: BrowserContext,
  visualPackage: VisualPackage,
  sites: Record<string, Record<string, string>>,
  options: { holdClaim?: Promise<void> } = {},
): Promise<Sites> {
  const api: ApiCall[] = [];
  const pickerFiles: string[] = [];
  for (const [origin, pages] of Object.entries(sites)) {
    await context.route(`${origin}/**`, async (route) => {
      const request = route.request();
      const { pathname } = new URL(request.url());
      if (pathname.startsWith("/api/")) {
        const call = await callOf(request);
        api.push(call);
        if (pathname === CLAIM_PATH) {
          await options.holdClaim;
          await route.fulfill({
            status: 201,
            contentType: "application/json",
            body: JSON.stringify({ expires_at: "2026-11-27T20:02:00Z" }),
          });
        } else {
          await route.fulfill({ status: 404, contentType: "application/json", body: "{}" });
        }
        return;
      }
      if (pathname === "/controlvar-visual.js") {
        await route.fulfill({ contentType: contentType(pathname), body: visualPackage.classicScript });
        return;
      }
      if (pathname === PICKER_PATH) {
        pickerFiles.push(request.url());
        await route.fulfill({ contentType: contentType(pathname), body: pickerScript(visualPackage) });
        return;
      }
      const page = pages[pathname];
      if (page !== undefined) {
        await route.fulfill({ contentType: contentType(".html"), body: page });
        return;
      }
      await route.fulfill({ status: 404, contentType: "text/plain", body: "not found" });
    });
  }
  return { api, pickerFiles, claims: () => api.filter((call) => call.path === CLAIM_PATH) };
}

/** The snippet for a site page on `origin`, with the editor on EDITOR. */
export function siteSnippet(origin: string, attributes: Record<string, string | true> = {}): string {
  const all: Record<string, string | true> = {
    "data-api-url": origin,
    "data-api-key": "test-website-key",
    "data-editor-origin": EDITOR,
    ...attributes,
  };
  const rendered = Object.entries(all)
    .map(([name, value]) => (value === true ? ` ${name}` : ` ${name}="${value}"`))
    .join("");
  return `<script src="/controlvar-visual.js"${rendered}></script>`;
}

export function sitePage(origin: string, attributes: Record<string, string | true> = {}, body = "<p>page</p>"): string {
  return html(siteSnippet(origin, attributes), body);
}

/** The frame showing the panel page, once it has loaded. */
export async function panelFrame(page: Page): Promise<Frame> {
  await expect
    .poll(() => page.frames().some((frame) => frame.url() === PANEL_URL), { message: "a frame showing the panel" })
    .toBe(true);
  const frame = page.frames().find((candidate) => candidate.url() === PANEL_URL) as Frame;
  await frame.waitForLoadState("load");
  return frame;
}

/** Waits until the panel shows the session's heading: the exchange answered 201. */
export async function panelOpened(frame: Frame): Promise<void> {
  await expect(frame.getByRole("heading", { name: `Editing: ${EXPERIMENT.name}` })).toBeVisible();
}

/** Frames the panel page from a script of `page` (not the visual script). */
export async function framePanel(page: Page): Promise<Frame> {
  await page.evaluate((src) => {
    const frame = document.createElement("iframe");
    frame.src = src;
    frame.title = "the panel, in a frame of the page";
    document.body.appendChild(frame);
  }, PANEL_URL);
  return panelFrame(page);
}

export interface Stores {
  localStorage: string[];
  sessionStorage: string[];
  cookie: string;
  indexedDB: string[];
  caches: string[];
}

/** Everything in a frame's five stores: storage keys, cookies, IndexedDB databases and Cache Storage names. */
export async function storesOf(frame: Frame): Promise<Stores> {
  return frame.evaluate(async () => {
    const keys = (storage: Storage) => Array.from({ length: storage.length }, (_, i) => storage.key(i) as string);
    const databases = typeof indexedDB.databases === "function" ? await indexedDB.databases() : [];
    const cacheNames = typeof caches !== "undefined" ? await caches.keys() : [];
    return {
      localStorage: keys(localStorage),
      sessionStorage: keys(sessionStorage),
      cookie: document.cookie,
      indexedDB: databases.map((database) => String(database.name)),
      caches: cacheNames,
    };
  });
}

export const EMPTY_STORES: Stores = { localStorage: [], sessionStorage: [], cookie: "", indexedDB: [], caches: [] };

export { EDITOR, SECOND, SITE };
