import { type Page } from "@playwright/test";
import { test, expect } from "./fixtures/auth.fixture";
import { API_URL, TOKEN_STORAGE_KEY } from "./env";

/**
 * The Feature Flags and Experiments lists with more rows than the API answers
 * in one page (100), read through the real API (#2773). The Jest tests of the
 * same two lists mock the paging calls.
 *
 * Each test creates ROWS rows of one kind, opens the list, and requires every
 * one of its own rows to be there exactly once. It finds them by a name prefix
 * unique to the run, so rows that were already there, a stopped run's
 * included, are neither counted nor touched. It deletes its rows in `finally`.
 *
 * Requests: the API allows 300 a minute for each address and path. The creates
 * of one test share a path with the list's own reads, about 105 requests; each
 * delete has a path of its own.
 *
 * Runs in the nightly `extended` project, not on pull requests.
 */

/** One more than the API's page of 100, so one page can never hold them all. */
const ROWS = 101;

interface Kind {
  /** What the failure text calls the rows. */
  plural: string;
  /** The dashboard page, and the last part of the API collection's path. */
  path: "feature-flags" | "experiments";
  tableTestId: string;
  linkTestId: string;
  body: (name: string, key: string) => Record<string, unknown>;
  /** What the delete route takes besides the id in its path. */
  deleteQuery: (id: string) => string;
}

const FLAGS: Kind = {
  plural: "feature flags",
  path: "feature-flags",
  tableTestId: "flags-table",
  linkTestId: "flag-link",
  body: (name, key) => ({ name, key }),
  deleteQuery: () => "",
};

const EXPERIMENTS: Kind = {
  plural: "experiments",
  path: "experiments",
  tableTestId: "experiments-table",
  linkTestId: "experiment-link",
  body: (name, key) => ({
    name,
    key,
    experiment_type: "a_b",
    variants: [
      { name: "Control", is_control: true, traffic_allocation: 50 },
      { name: "Treatment", is_control: false, traffic_allocation: 50 },
    ],
    metrics: [{ name: "Purchase", event_name: "purchase", metric_type: "conversion", is_primary: true }],
  }),
  // Only a draft can be deleted, and the route takes its id again.
  deleteQuery: (id) => `?experiment_key=${id}`,
};

async function adminHeaders(page: Page): Promise<Record<string, string>> {
  await page.goto("/");
  const token = await page.evaluate((key) => window.localStorage.getItem(key), TOKEN_STORAGE_KEY);
  expect(token, "the admin session has a token").toBeTruthy();
  return { Authorization: `Bearer ${token}` };
}

/**
 * Create ROWS rows of `kind`, open its list, run `more` on the open page, and
 * delete the rows, after a failed check too. A test timeout or a killed run
 * can leave them; the next run passes with them there.
 */
async function everyRowIsListed(page: Page, kind: Kind, more?: () => Promise<void>): Promise<void> {
  const headers = await adminHeaders(page);
  const collection = `${API_URL}/api/v1/${kind.path}/`;
  const stamp = Date.now();
  const names: string[] = [];
  const ids: string[] = [];
  try {
    // One at a time: the experiment list is ordered by creation time alone,
    // so its rows need different ones.
    for (let n = 1; n <= ROWS; n += 1) {
      const serial = String(n).padStart(3, "0");
      const name = `E2E page ${stamp} ${serial}`;
      const created = await page.request.post(collection, {
        headers,
        data: kind.body(name, `e2e_page_${stamp}_${serial}`),
      });
      expect(created.status(), `create ${name}: ${await created.text()}`).toBe(201);
      ids.push(((await created.json()) as { id: string }).id);
      names.push(name);
    }

    await page.goto(`/${kind.path}`);
    // The table appears once, after the page has read the whole list.
    await expect(page.getByTestId(kind.tableTestId)).toBeVisible({ timeout: 30_000 });
    const links = await page.getByTestId(kind.linkTestId).allInnerTexts();
    const mine = links.map((text) => text.trim()).filter((text) => text.startsWith(`E2E page ${stamp} `));
    const missing = names.filter((name) => !mine.includes(name));
    expect
      .soft(
        missing.length,
        `${kind.plural}: ${missing.length} of the ${ROWS} created are missing from the list, first missing: ${missing[0] ?? "none"}`,
      )
      .toBe(0);
    // A row read on two pages would be listed twice.
    expect
      .soft(mine.length - new Set(mine).size, `${kind.plural}: created rows listed more than once`)
      .toBe(0);
    await more?.();
  } finally {
    const left: string[] = [];
    for (const id of ids) {
      const removed = await page.request
        .delete(`${collection}${id}${kind.deleteQuery(id)}`, { headers })
        .catch(() => null);
      if (removed?.status() !== 204) left.push(id);
    }
    expect
      .soft(left.length, `${kind.plural}: ${left.length} created rows were not deleted, first: ${left[0] ?? "none"}`)
      .toBe(0);
  }
}

test.describe("Lists longer than one page", () => {
  test("the Feature Flags list shows every one of 101 new flags", async ({ adminPage }) => {
    test.setTimeout(180_000);
    await everyRowIsListed(adminPage, FLAGS, async () => {
      // The one total this page states, "Showing N of M flags.", is for a list
      // that is short of the API's count. Nothing may be short here.
      await expect
        .soft(adminPage.getByTestId("flag-limit-notice"), "the page says it shows only some of the flags")
        .toHaveCount(0);
    });
  });

  // This page states no total.
  test("the Experiments list shows every one of 101 new experiments", async ({ adminPage }) => {
    test.setTimeout(180_000);
    await everyRowIsListed(adminPage, EXPERIMENTS);
  });
});
