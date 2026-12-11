import { existsSync, readFileSync, statSync } from "node:fs";
import { join, normalize, sep } from "node:path";
import AxeBuilder from "@axe-core/playwright";
import type { BrowserContext, Page } from "@playwright/test";
import { TOKEN_STORAGE_KEY } from "../../env";
import { contentType, EDITOR, SITE } from "../editor";
import { expect, test } from "../runtime.fixture";
import { abortOthers, FRONTEND } from "./panel";

/**
 * A visual experiment's page in the dashboard (#1545), from the static
 * export, the API stubbed: each variant row's [Open a phone-sized window]
 * opens a window named controlvar-phone, 390 by 844, on the variant's
 * preview link, and says so when the browser blocks it; [Show a code for
 * your phone] draws the code beside the link; [Create a key for your
 * website] shows the key once. The page has no axe issue with them open.
 */

const BUILD = join(FRONTEND, "out");
const EXPERIMENT_ID = "0d9c2b8e-7f3a-4c5b-9a1e-2f6d8c4b3a10";
const PREVIEW_URL = `${SITE}/shop/?controlvar_preview=pv_${"P".repeat(40)}`;
const KEY = "a-new-website-key-shown-once";
const STAMPS = { experiment_id: EXPERIMENT_ID, created_at: "2026-10-01T10:00:00Z", updated_at: "2026-10-01T10:00:00Z" };

const USER = {
  id: "11111111-1111-4111-8111-111111111111",
  username: "admin",
  email: "admin@example.test",
  full_name: "Admin",
  role: "ADMIN",
  is_active: true,
  is_superuser: true,
  auth_provider: "local",
};

const EXPERIMENT = {
  id: EXPERIMENT_ID,
  name: "Homepage headline",
  key: "homepage-headline",
  description: null,
  hypothesis: null,
  experiment_type: "a_b",
  status: "draft",
  targeting_rules: null,
  tags: null,
  owner_id: USER.id,
  start_date: null,
  end_date: null,
  created_at: "2026-09-01T10:00:00Z",
  updated_at: "2026-09-01T10:00:00Z",
  sequential_testing_enabled: false,
  visual_config: { version: 1, editor_url: `${SITE}/shop/`, pages: [{ match: "prefix", url: `${SITE}/shop/` }], goals: [] },
  design_etag: "a".repeat(64),
  variants: [
    { id: "v-1", name: "Control", description: null, is_control: true, traffic_allocation: 50, configuration: null, visual_changes: null, ...STAMPS },
    {
      id: "v-2",
      name: "Variant B",
      description: null,
      is_control: false,
      traffic_allocation: 50,
      configuration: null,
      visual_changes: { version: 1, changes: [{ op: "set_text", selector: "h1", text: "Free shipping" }] },
      ...STAMPS,
    },
  ],
  metrics: [
    {
      id: "m-1",
      name: "Add to cart",
      description: null,
      event_name: "click_add_to_cart",
      metric_type: "conversion",
      is_primary: true,
      aggregation_method: "mean",
      minimum_sample_size: 100,
      expected_effect: null,
      event_value_path: null,
      lower_is_better: false,
      conversion_window_hours: null,
      ...STAMPS,
    },
  ],
};

interface Dashboard {
  api: { method: string; path: string; body: unknown }[];
}

/** A file of the export by the path it is served at: the page's HTML or a /_next/ file. */
function exported(pathname: string): { path: string; type: string } | null {
  const candidates = pathname.startsWith("/_next/")
    ? [pathname]
    : pathname.startsWith("/experiments/") && pathname.split("/").length === 3
      ? ["/experiments/[id].html"]
      : [`${pathname}.html`, `${pathname}/index.html`];
  for (const candidate of candidates) {
    const path = normalize(join(BUILD, decodeURIComponent(candidate)));
    if (path.startsWith(BUILD + sep) && existsSync(path) && statSync(path).isFile()) return { path, type: contentType(path) };
  }
  return null;
}

/** The dashboard on EDITOR, signed in as an administrator; its API answers from here, and unknown reads get 404. */
async function routeDashboard(context: BrowserContext): Promise<Dashboard> {
  const api: Dashboard["api"] = [];
  await context.addInitScript(
    ([editor, key, token]) => {
      if (location.origin === editor) localStorage.setItem(key, token);
    },
    [EDITOR, TOKEN_STORAGE_KEY, `test-token-${"t".repeat(20)}`] as const,
  );
  await context.route(`${EDITOR}/**`, async (route) => {
    const request = route.request();
    const { pathname } = new URL(request.url());
    if (pathname.startsWith("/api/")) {
      let body: unknown = request.postData();
      try {
        body = request.postDataJSON();
      } catch {
        // not JSON
      }
      api.push({ method: request.method(), path: pathname, body });
      const json = (status: number, value: unknown) => route.fulfill({ status, contentType: "application/json", body: JSON.stringify(value) });
      if (pathname === "/api/v1/auth/me" || pathname === "/api/v1/users/me") return json(200, USER);
      if (pathname === `/api/v1/experiments/${EXPERIMENT_ID}`) return json(200, EXPERIMENT);
      if (pathname === `/api/v1/experiments/${EXPERIMENT_ID}/visual/preview-links` && request.method() === "POST") {
        return json(201, { url: PREVIEW_URL, expires_at: "2099-01-01T00:00:00Z", variant_id: "v-2" });
      }
      if (pathname === "/api/v1/api-keys" || pathname === "/api/v1/api-keys/") {
        if (request.method() === "POST") {
          return json(201, { id: "k-1", name: (body as { name: string }).name, key: KEY, environment: "production", scopes: [], is_active: true });
        }
        return json(200, []);
      }
      return json(404, { detail: "Not Found" });
    }
    const file = exported(pathname);
    if (file === null) return route.fulfill({ status: 404, contentType: "text/plain", body: "not found" });
    return route.fulfill({ contentType: file.type, body: readFileSync(file.path) });
  });
  return { api };
}

/** The preview link's page on SITE, with what Panel check D reads. */
async function routePreview(context: BrowserContext): Promise<void> {
  await context.route(`${SITE}/**`, async (route) => {
    await route.fulfill({
      contentType: "text/html",
      body: `<!doctype html><html><body><h1>Shop</h1><script>window.__openedBy = window.opener === null ? "none" : "a window";</script></body></html>`,
    });
  });
}

/** Variant B's preview controls. */
const variantB = (page: Page) => page.getByRole("group", { name: "Preview: Variant B" });

async function openExperiment(page: Page, context: BrowserContext): Promise<Dashboard> {
  await abortOthers(context);
  const dashboard = await routeDashboard(context);
  await routePreview(context);
  await page.goto(`${EDITOR}/experiments/${EXPERIMENT_ID}`, { waitUntil: "load" });
  await expect(variantB(page).getByRole("button", { name: "Open a phone-sized window" })).toBeVisible();
  return dashboard;
}

test("the phone-sized window opens on the variant's preview link at 390 by 844, under its own name", async ({ page, context, browserName }) => {
  test.skip(browserName !== "chromium", "the window's size and name are checked in Chromium");
  const dashboard = await openExperiment(page, context);
  const popup = context.waitForEvent("page");
  await variantB(page).getByRole("button", { name: "Open a phone-sized window" }).click();
  const win = await popup;
  await win.waitForURL(PREVIEW_URL);
  await win.waitForLoadState("load");
  const seen = await win.evaluate(() => ({
    width: window.innerWidth,
    height: window.innerHeight,
    name: window.name,
    openedBy: (window as unknown as { __openedBy: string }).__openedBy,
  }));
  expect(seen.width, "the window's width").toBe(390);
  expect(seen.height, "the window's height").toBe(844);
  expect(seen.name, "the window's name").toBe("controlvar-phone");
  expect(seen.openedBy, "Panel check D").toBe("none");
  const minted = dashboard.api.filter((call) => call.method === "POST" && call.path.endsWith("/visual/preview-links"));
  expect(minted.map((call) => call.body)).toEqual([{ variant_id: "v-2" }]);
});

test("a blocked window says so, and nothing is minted for it", async ({ page, context }) => {
  await context.addInitScript(() => {
    window.open = () => null;
  });
  const dashboard = await openExperiment(page, context);
  await variantB(page).getByRole("button", { name: "Open a phone-sized window" }).click();
  await expect(page.getByText("Your browser blocked the window. Allow pop-ups for this site, or open the preview on your phone.")).toBeVisible();
  expect(dashboard.api.filter((call) => call.method === "POST")).toEqual([]);
});

test("no axe issues on the experiment's page with the preview code and a new website key shown", async ({ page, context }) => {
  await openExperiment(page, context);
  await variantB(page).getByRole("button", { name: "Show a code for your phone" }).click();
  await expect(page.getByRole("img", { name: "Code that opens the preview of Variant B on your phone" })).toBeVisible();
  await page.getByRole("button", { name: "Create a key for your website" }).first().click();
  // The key is shown once on its own and again inside the website's tag; exact text finds the key itself.
  await expect(page.getByText(KEY, { exact: true })).toBeVisible();
  const results = await new AxeBuilder({ page }).include("main").analyze();
  const issues = results.violations.map((violation) => `${violation.id}: ${violation.nodes.map((node) => node.target.join(" ")).join(", ")}`);
  expect(issues, "axe issues on the experiment's page").toEqual([]);
});
