import { expect, test, type Page } from "@playwright/test";
import { spawn, type ChildProcessWithoutNullStreams } from "node:child_process";
import { randomBytes } from "node:crypto";
import { join } from "node:path";
import { BASE_URL, TOKEN_STORAGE_KEY } from "./env";

/**
 * Sign in with SAML from the dashboard (#123).
 *
 * Runs in the `browser-e2e` job's SSO steps, against the SSO API those steps
 * start (`ENVIRONMENT=test`, `PUBLIC_BASE_URL` set). This file starts its own
 * identity provider, `modules/backend/tests/integration/sso/fake_saml_idp.py`,
 * on 127.0.0.1 -- another site than the dashboard's `localhost`, so the
 * provider's POST to the ACS is a cross-site form post -- and creates its own
 * SAML configuration through the API, for a domain of this run only: both
 * steps share one database, and a domain has one configuration.
 *
 *   SSO_API_BASE     where the dashboard's API is (default: same origin)
 *   SSO_PYTHON       the Python that runs the provider (default: python)
 *   E2E_ADMIN_EMAIL, E2E_ADMIN_PASSWORD   the seeded administrator
 */

const API_BASE = (process.env.SSO_API_BASE ?? BASE_URL).replace(/\/+$/, "");
const PROVIDER = join(__dirname, "..", "..", "..", "modules", "backend", "tests", "integration", "sso", "fake_saml_idp.py");
const IDP_ENTITY_ID = "https://idp.example.test/saml";
const DOMAIN = `saml-${Date.now()}-${randomBytes(3).toString("hex")}.example.com`;
const USER_EMAIL = `e2e-saml@${DOMAIN}`;

let provider: ChildProcessWithoutNullStreams | undefined;
let idpUrl = "";
let acsUrl = "";

function started(child: ChildProcessWithoutNullStreams): Promise<number> {
  return new Promise((resolve, reject) => {
    let out = "";
    const timer = setTimeout(() => reject(new Error(`the fake SAML IdP did not start: ${out}`)), 30_000);
    child.stdout.on("data", (chunk: Buffer) => {
      out += chunk.toString();
      const ready = /READY (\d+)/.exec(out);
      if (ready) {
        clearTimeout(timer);
        resolve(Number(ready[1]));
      }
    });
    child.on("exit", (code) => reject(new Error(`the fake SAML IdP exited (${code}): ${out}`)));
  });
}

async function adminToken(): Promise<string> {
  const res = await fetch(`${API_BASE}/api/v1/auth/login`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({
      email: process.env.E2E_ADMIN_EMAIL ?? "admin@demo.com",
      password: process.env.E2E_ADMIN_PASSWORD ?? "Demo1234!",
    }),
  });
  expect(res.status).toBe(200);
  return (await res.json()).access_token;
}

test.beforeAll(async () => {
  provider = spawn(process.env.SSO_PYTHON ?? "python", [PROVIDER, USER_EMAIL]);
  idpUrl = `http://127.0.0.1:${await started(provider)}`;
  const certificate = await (await fetch(`${idpUrl}/certificate`)).text();
  const token = await adminToken();
  const created = await fetch(`${API_BASE}/api/v1/auth/sso/configs`, {
    method: "POST",
    headers: { "content-type": "application/json", authorization: `Bearer ${token}` },
    body: JSON.stringify({
      org_name: "SAML E2E",
      org_domain: DOMAIN,
      provider_type: "saml",
      entity_id: IDP_ENTITY_ID,
      sso_url: `${idpUrl}/sso`,
      x509_certificate: certificate,
      role_mapping: {},
      is_enforced: false,
      is_active: true,
    }),
  });
  expect(created.status).toBe(201);
  const { id } = await created.json();
  // The ACS URL the IdP is told to post to: the configuration's metadata names it.
  const metadata = await (await fetch(`${API_BASE}/api/v1/auth/sso/saml/${id}/metadata`)).text();
  const location = /AssertionConsumerService[^>]*Location="([^"]+)"/.exec(metadata);
  expect(location).not.toBeNull();
  acsUrl = location![1];
});

test.afterAll(() => {
  provider?.kill();
});

async function signInWithSso(page: Page, from: string): Promise<void> {
  await page.goto(from);
  await page.waitForURL(/\/login\?next=/, { timeout: 30_000 });
  await page.getByTestId("sso-open").click();
  await page.getByTestId("sso-email").fill(USER_EMAIL);
  await page.getByTestId("sso-submit").click();
}

test.describe("SAML sign-in from the dashboard", () => {
  test.describe.configure({ mode: "serial" });

  test("@journey signs in through a SAML identity provider on another site", async ({ page }) => {
    const exchanges: string[] = [];
    const acsAnswers: number[] = [];
    page.on("request", (req) => {
      if (req.method() === "POST" && req.url().includes("/api/v1/auth/sso/exchange")) exchanges.push(req.url());
    });
    page.on("response", (res) => {
      if (res.url() === acsUrl) acsAnswers.push(res.status());
    });

    await signInWithSso(page, "/feature-flags");

    await page.waitForURL(/\/feature-flags$/, { timeout: 60_000 });
    await expect(page.getByTestId("app-shell")).toBeVisible();
    const token = await page.evaluate((key) => window.localStorage.getItem(key), TOKEN_STORAGE_KEY);
    expect(token).toBeTruthy();
    expect(acsAnswers).toEqual([303]);
    expect(exchanges).toHaveLength(1);
  });

  test("a sign-in started from the identity provider's portal is refused", async ({ page }) => {
    await page.goto(`${idpUrl}/portal?acs=${encodeURIComponent(acsUrl)}`);
    await page.waitForURL(/\/login\?/, { timeout: 30_000 });
    await expect(page.getByTestId("login-error")).toContainText(
      "This sign-in was started from your identity provider's portal. Start it here: choose Sign in with SSO and enter your work email.",
    );
  });
});
