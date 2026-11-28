import type { BrowserContext, Frame, Page } from "@playwright/test";
import { FRAME_SELECTOR, html, newTicket, storageKeys } from "../editor";
import { expect, test } from "../runtime.fixture";
import {
  abortOthers,
  CLAIM_PATH,
  EDITOR,
  panelFrame,
  panelOpened,
  PANEL_PATH,
  PANEL_URL,
  routeEditor,
  routeSites,
  SITE,
  sitePage,
  siteSnippet,
  storesOf,
  EMPTY_STORES,
} from "./panel";

/**
 * The visual editor's real panel (#1545), served from the dashboard's build
 * with its own headers, signing in with the claim the page hands it: it runs
 * under its policy and hydrates, signs in before any consent() call, gets no
 * Referer, and reads and writes no browser storage.
 */

const READY = "visual-editor-panel-ready";

/** Records each frame's Content-Security-Policy violations from document start. */
async function recordViolations(context: BrowserContext): Promise<void> {
  await context.addInitScript(() => {
    const seen: string[] = [];
    (window as unknown as { __violations: string[] }).__violations = seen;
    document.addEventListener("securitypolicyviolation", (event) => {
      seen.push(`${event.violatedDirective} ${event.blockedURI}`);
    });
  });
}

async function violations(frame: Frame): Promise<string[]> {
  return frame.evaluate(() => (window as unknown as { __violations?: string[] }).__violations ?? []);
}

async function openOn(page: Page, path: string): Promise<Frame> {
  await page.goto(`${SITE}${path}#controlvar-editor=${newTicket()}`, { waitUntil: "load" });
  return panelFrame(page);
}

test.describe("the real panel", () => {
  test("runs under its own policy: no violation, and it hydrates and signs in", async ({ page, context, visualPackage }) => {
    await abortOthers(context);
    await recordViolations(context);
    const editor = await routeEditor(context);
    await routeSites(context, visualPackage, { [SITE]: { "/a/b": sitePage(SITE) } });
    const frame = await openOn(page, "/a/b");
    await expect(frame.getByTestId(READY), "panel never hydrated").toBeVisible();
    await panelOpened(frame);
    const found = await violations(frame);
    expect(found.length, `violations ${found.length} != 0: ${JSON.stringify(found)}`).toBe(0);
    expect(editor.exchanges().length, "exchanges").toBe(1);
  });

  test("opened on its own, it hydrates under its policy and waits", async ({ page, context }) => {
    await abortOthers(context);
    await recordViolations(context);
    const editor = await routeEditor(context);
    const response = await page.goto(PANEL_URL, { waitUntil: "load" });
    const policy = (await response?.allHeaders())?.["content-security-policy"] ?? "";
    expect(policy, "the panel's policy").toMatch(/script-src 'self' 'sha256-[A-Za-z0-9+/]{43}='; /);
    await expect(page.getByTestId(READY), "panel never hydrated").toBeVisible();
    await expect(page.getByText("Waiting for your page.")).toBeVisible();
    expect(await page.evaluate(() => (window as unknown as { __violations: string[] }).__violations)).toEqual([]);
    expect(editor.api, "API calls").toEqual([]);
  });
});

test("with data-require-consent, before consent(): the claim is the page's one request and the panel signs in", async ({
  page,
  context,
  visualPackage,
}) => {
  await abortOthers(context);
  const editor = await routeEditor(context);
  const sites = await routeSites(context, visualPackage, {
    [SITE]: { "/a/b": sitePage(SITE, { "data-require-consent": true }) },
  });
  const frame = await openOn(page, "/a/b");
  await expect.poll(() => editor.exchanges().length, { message: `exchanges ${editor.exchanges().length} != 1` }).toBe(1);
  await panelOpened(frame);
  expect(sites.api.map((call) => call.path), "the page's API requests").toEqual([CLAIM_PATH]);
  expect(Object.keys(sites.api[0].body as object).sort(), "claim body keys").toEqual(["claim", "ticket"]);
  expect((editor.exchanges()[0].body as { claim?: string }).claim).toBe((sites.api[0].body as { claim: string }).claim);
  expect(await storageKeys(page), "the page's storage keys").toEqual(["session:controlvar_editor_open"]);
});

test("the panel's own request carries no Referer, whatever the page's policy", async ({ page, context, visualPackage }) => {
  await abortOthers(context);
  const editor = await routeEditor(context);
  await routeSites(context, visualPackage, {
    [SITE]: { "/a/b/page": html(`<meta name="referrer" content="unsafe-url">${siteSnippet(SITE)}`, "<p>page</p>") },
  });
  await page.goto(`${SITE}/a/b/page?email=a%40b.c#controlvar-editor=${newTicket()}`, { waitUntil: "load" });
  await panelFrame(page);
  expect(editor.panelRequests.map((headers) => headers.referer ?? null), "referer").toEqual([null]);
});

/**
 * Wraps the panel frame's localStorage and sessionStorage in Proxies that
 * record each key read and every other use, and records each use of
 * IndexedDB, Cache Storage and document.cookie, from document start.
 */
async function recordPanelStorage(context: BrowserContext): Promise<void> {
  await context.addInitScript(
    ([origin, path]) => {
      if (location.origin !== origin || location.pathname !== path) return;
      const record = { read: [] as string[], other: [] as string[] };
      (window as unknown as { __storageUse: typeof record }).__storageUse = record;
      for (const area of ["localStorage", "sessionStorage"] as const) {
        const real = window[area];
        const proxy = new Proxy(real, {
          get(target, prop) {
            if (prop === "getItem") return (key: string) => (record.read.push(String(key)), target.getItem(key));
            if (prop === "setItem") {
              return (key: string, value: string) => (record.other.push(`${area}.setItem ${key}`), target.setItem(key, value));
            }
            if (prop === "removeItem") return (key: string) => (record.other.push(`${area}.removeItem ${key}`), target.removeItem(key));
            if (prop === "key") return (index: number) => (record.other.push(`${area}.key`), target.key(index));
            if (prop === "clear") return () => (record.other.push(`${area}.clear`), target.clear());
            if (typeof prop === "string") {
              if (prop === "length") record.other.push(`${area}.length`);
              else record.read.push(prop);
            }
            return Reflect.get(target, prop, target);
          },
          set(target, prop, value) {
            record.other.push(`${area}[${String(prop)}] =`);
            return Reflect.set(target, prop, value, target);
          },
        });
        Object.defineProperty(window, area, { configurable: true, get: () => proxy });
      }
      for (const name of ["open", "deleteDatabase", "databases"] as const) {
        const method = (indexedDB as unknown as Record<string, (...args: unknown[]) => unknown>)[name];
        if (typeof method !== "function") continue;
        (indexedDB as unknown as Record<string, unknown>)[name] = (...args: unknown[]) => {
          record.other.push(`indexedDB.${name} ${String(args[0] ?? "")}`);
          return method.apply(indexedDB, args);
        };
      }
      if (typeof caches !== "undefined") {
        for (const name of ["open", "keys", "has", "delete", "match"] as const) {
          const method = (caches as unknown as Record<string, (...args: unknown[]) => unknown>)[name];
          (caches as unknown as Record<string, unknown>)[name] = (...args: unknown[]) => {
            record.other.push(`caches.${name}`);
            return method.apply(caches, args);
          };
        }
      }
      const cookie = Object.getOwnPropertyDescriptor(Document.prototype, "cookie");
      if (cookie?.get && cookie.set) {
        const { get, set } = cookie;
        Object.defineProperty(document, "cookie", {
          configurable: true,
          get() {
            record.other.push("document.cookie read");
            return get.call(document);
          },
          set(value: string) {
            record.other.push("document.cookie write");
            set.call(document, value);
          },
        });
      }
    },
    [EDITOR, PANEL_PATH] as const,
  );
}

test("the panel reads no storage key and leaves all five stores empty after signing in", async ({ page, context, visualPackage }) => {
  await abortOthers(context);
  await recordPanelStorage(context);
  await routeEditor(context);
  await routeSites(context, visualPackage, { [SITE]: { "/a/b": sitePage(SITE) } });
  const frame = await openOn(page, "/a/b");
  await panelOpened(frame);
  const used = await frame.evaluate(() => {
    const record = (window as unknown as { __storageUse: { read: string[]; other: string[] } }).__storageUse;
    return { read: record.read.slice(), other: record.other.slice() };
  });
  expect(used.read, `keys read [${used.read.join(", ")}] != []`).toEqual([]);
  expect(used.other, "other storage use").toEqual([]);
  expect(await storesOf(frame), "the panel's stores").toEqual(EMPTY_STORES);
  await expect(page.locator(FRAME_SELECTOR)).toHaveCount(1);
});
