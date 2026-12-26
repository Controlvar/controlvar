import type { Page } from "@playwright/test";
import { test, expect } from "./fixtures/auth.fixture";
import { API_URL, TOKEN_STORAGE_KEY } from "./env";

/**
 * Journey: pages reflow at 320 px (#2207; #2707 and #2708 added an experiment
 * whose variants have no configuration and a flag's page with its schedule form
 * open).
 *
 * WCAG 2.1 1.4.10 (Reflow): at 320 CSS px wide a page must not scroll
 * sideways. `document.documentElement.scrollWidth` equals `window.innerWidth`
 * when it does not. Content that cannot wrap, such as a configuration block,
 * scrolls inside its own box. jsdom lays nothing out, so the unit tests read
 * the markup and this journey measures. The three checks are soft, so one run
 * names every page that is too wide.
 *
 * An ordinary DEVELOPER owns the draft it creates here and deletes it in
 * `finally`; the journey database is shared.
 */

const LONG_NAME = "Checkout button copy variant with a rather long name";
const WIDE_CONFIGURATION = {
  endpoint: "https://example.com/a/very/long/path/that/does/not/break/anywhere/at/all/0123456789",
  layout: { columns: 2, gutter: "16px" },
};

async function overflow(page: Page): Promise<{ scrollWidth: number; innerWidth: number; wide: string[] }> {
  return page.evaluate(() => {
    const width = window.innerWidth;
    const wide = Array.from(document.querySelectorAll<HTMLElement>("body *"))
      .filter((el) => el.getBoundingClientRect().right > width + 0.5)
      .slice(0, 8)
      .map((el) => `${el.tagName.toLowerCase()}${el.dataset.testid ? `[${el.dataset.testid}]` : ""}.${String(el.className).slice(0, 60)}`);
    return { scrollWidth: document.documentElement.scrollWidth, innerWidth: width, wide };
  });
}

async function expectReflow(page: Page, where: string): Promise<void> {
  const m = await overflow(page);
  expect.soft(m.scrollWidth, `${where} at 320 px: widest elements ${JSON.stringify(m.wide)}`).toBe(m.innerWidth);
}

test.describe("Journey: reflow at 320 px", () => {
  test("the advanced form, a draft's design edit and the experiment page fit in 320 px", async ({ sessions }) => {
    const page = await (await sessions("developer")).newPage();
    const stamp = Date.now();
    let headers: Record<string, string> = {};
    let draftId: string | null = null;
    try {
      await page.goto("/experiments");
      await expect(page.getByTestId("experiments-table")).toBeVisible({ timeout: 15_000 });
      const token = await page.evaluate((key) => window.localStorage.getItem(key), TOKEN_STORAGE_KEY);
      expect(token, "the developer session has a token").toBeTruthy();
      headers = { Authorization: `Bearer ${token}` };

      const created = await page.request.post(`${API_URL}/api/v1/experiments/`, {
        headers,
        data: {
          name: `E2E Reflow ${stamp}`,
          key: `e2e_reflow_${stamp}_${"a_long_key_".repeat(5)}`,
          experiment_type: "a_b",
          variants: [
            {
              name: "Control",
              description: "The page as it is",
              is_control: true,
              traffic_allocation: 34,
              configuration: WIDE_CONFIGURATION,
            },
            {
              name: LONG_NAME,
              description: "A change to the label",
              is_control: false,
              traffic_allocation: 33,
              configuration: WIDE_CONFIGURATION,
            },
            {
              name: "Green button",
              description: "A green button",
              is_control: false,
              traffic_allocation: 33,
              configuration: { color: "green" },
            },
          ],
          metrics: [
            {
              name: "Purchases",
              description: "Orders placed",
              event_name: "purchase",
              metric_type: "conversion",
              is_primary: true,
              aggregation_method: "count",
              minimum_sample_size: 100,
              expected_effect: 0.1,
            },
          ],
        },
      });
      expect(created.status(), await created.text()).toBe(201);
      draftId = ((await created.json()) as { id: string }).id;

      await page.setViewportSize({ width: 320, height: 700 });

      await page.goto("/experiments/new?advanced");
      await expect(page.getByTestId("variant-row-0")).toBeVisible({ timeout: 15_000 });
      await expectReflow(page, "the advanced form");

      await page.goto(`/experiments/${draftId}`);
      await expect(page.getByTestId("experiment-detail")).toBeVisible({ timeout: 15_000 });
      await expect(page.getByTestId("variants-table")).toBeVisible();
      await expectReflow(page, "the experiment page");

      await page.getByTestId("experiment-edit-variants").click();
      await expect(page.getByTestId("design-form")).toBeVisible();
      await expectReflow(page, "the design edit");
    } finally {
      if (draftId) {
        const removed = await page.request.delete(
          `${API_URL}/api/v1/experiments/${draftId}?experiment_key=${draftId}`,
          { headers },
        );
        expect.soft(removed.status(), `DELETE the journey's draft ${draftId}`).toBe(204);
      }
      await page.close();
    }
  });

  // #2707: a variant with no configuration holds a visually hidden "None", which
  // escaped the Variants section's own scrolling and made the page 344 px wide.
  // #2708: a datetime-local input's minimum width widened the schedule form, and
  // with it the flag page: 324 px with the form open, 350 px with a time-based stage.
  test("an experiment whose variants have no configuration, and a flag's page with the schedule form open, fit in 320 px", async ({
    sessions,
  }) => {
    const page = await (await sessions("developer")).newPage();
    const stamp = Date.now();
    let headers: Record<string, string> = {};
    let draftId: string | null = null;
    let flagId: string | null = null;
    try {
      await page.goto("/experiments");
      await expect(page.getByTestId("experiments-table")).toBeVisible({ timeout: 15_000 });
      const token = await page.evaluate((key) => window.localStorage.getItem(key), TOKEN_STORAGE_KEY);
      expect(token, "the developer session has a token").toBeTruthy();
      headers = { Authorization: `Bearer ${token}` };

      const created = await page.request.post(`${API_URL}/api/v1/experiments/`, {
        headers,
        data: {
          name: `E2E Reflow no configuration ${stamp}`,
          key: `e2e_reflow_none_${stamp}`,
          experiment_type: "a_b",
          variants: [
            { name: "Control", description: "The page as it is", is_control: true, traffic_allocation: 50 },
            { name: "Treatment", description: "A change to the label", is_control: false, traffic_allocation: 50 },
          ],
          metrics: [
            {
              name: "Purchases",
              description: "Orders placed",
              event_name: "purchase",
              metric_type: "conversion",
              is_primary: true,
              aggregation_method: "count",
              minimum_sample_size: 100,
              expected_effect: 0.1,
            },
          ],
        },
      });
      expect(created.status(), await created.text()).toBe(201);
      draftId = ((await created.json()) as { id: string }).id;

      const flag = await page.request.post(`${API_URL}/api/v1/feature-flags/`, {
        headers: { ...headers, "content-type": "application/json" },
        data: { key: `e2e_reflow_flag_${stamp}`, name: `E2E Reflow flag ${stamp}`, is_active: false, rollout_percentage: 0 },
      });
      expect(flag.status(), await flag.text()).toBe(201);
      flagId = ((await flag.json()) as { id: string }).id;

      await page.setViewportSize({ width: 320, height: 700 });

      await page.goto(`/experiments/${draftId}`);
      await expect(page.getByTestId("variants-table")).toBeVisible({ timeout: 15_000 });
      await expect(page.getByTestId("variant-configuration-none-0")).toBeAttached();
      await expectReflow(page, "an experiment whose variants have no configuration");

      await page.goto(`/feature-flags/${flagId}`);
      await page.getByTestId("rollout-schedule-create").click();
      const form = page.getByTestId("rollout-schedule-form");
      await expect(form).toBeVisible({ timeout: 15_000 });
      await expectReflow(page, "the flag page with the rollout schedule form open");
      await form.getByTestId("rollout-stage-trigger-input").first().selectOption("time_based");
      await expect(form.getByTestId("rollout-stage-start-input").first()).toBeVisible();
      await expectReflow(page, "the flag page with a time-based stage in the schedule form");
    } finally {
      if (draftId) {
        const removed = await page.request.delete(
          `${API_URL}/api/v1/experiments/${draftId}?experiment_key=${draftId}`,
          { headers },
        );
        expect.soft(removed.status(), `DELETE the journey's draft ${draftId}`).toBe(204);
      }
      if (flagId) {
        const removed = await page.request.delete(`${API_URL}/api/v1/feature-flags/${flagId}`, { headers });
        expect.soft(removed.status(), `DELETE the journey's flag ${flagId}`).toBe(204);
      }
      await page.close();
    }
  });

  test("a targeting condition keeps its inputs readable at phone width and one row on a desktop", async ({
    developerPage: page,
  }) => {
    const attribute = page.getByLabel("Group 1, condition 1 attribute");
    const value = page.getByLabel("Group 1, condition 1 value");
    const widthOf = async (locator: typeof attribute): Promise<number> => {
      const box = await locator.boundingBox();
      expect(box, "the control is laid out").not.toBeNull();
      return box?.width ?? 0;
    };

    await page.setViewportSize({ width: 390, height: 800 });
    await page.goto("/feature-flags/new");
    await page.getByTestId("add-group").first().click();
    await attribute.fill("country");
    await value.fill("US");
    expect.soft(await widthOf(attribute), "the attribute input at 390 px").toBeGreaterThanOrEqual(80);
    expect.soft(await widthOf(value), "the value input at 390 px").toBeGreaterThanOrEqual(80);

    await page.setViewportSize({ width: 1280, height: 800 });
    const tops = await page
      .getByTestId("condition-row")
      .first()
      .locator("input, select, button")
      .evaluateAll((els) => els.map((el) => Math.round(el.getBoundingClientRect().top)));
    expect(tops.length, "attribute, operator, value and remove").toBeGreaterThanOrEqual(4);
    expect(Math.max(...tops) - Math.min(...tops), `one row at 1280 px: tops ${JSON.stringify(tops)}`).toBeLessThanOrEqual(4);
  });
});
