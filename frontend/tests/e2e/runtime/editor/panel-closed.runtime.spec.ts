import type { BrowserContext, Frame, Page } from "@playwright/test";
import { FRAME_SELECTOR, newTicket, storageKeys } from "../editor";
import { expect, test, type VisualPackage } from "../runtime.fixture";
import {
  abortOthers,
  EMPTY_STORES,
  framePanel,
  panelFrame,
  panelOpened,
  routeEditor,
  routeSites,
  SITE,
  sitePage,
  storesOf,
  type Editor,
} from "./panel";

/**
 * Reloading or leaving the page closes the visual editor (#1545). The editor
 * tab, reloaded, says so and opens no panel; and the panel opened again in a
 * frame, in that tab or in a window the site opens from it, starts no
 * session and finds nothing stored.
 */

const RELOAD_TEXT =
  "Reloading or leaving the page closed the visual editor. Your saved changes are kept. Open the editor again from the experiment's page in Controlvar.";

interface Opened {
  editor: Editor;
  calls: number;
}

/** Opens the editor on SITE/a/b and waits until its panel has signed in. */
async function openEditor(page: Page, context: BrowserContext, visualPackage: VisualPackage): Promise<Opened> {
  await abortOthers(context);
  const editor = await routeEditor(context);
  // The site's pages wait for consent, so the script writes nothing for visitors and the stores stay the panel's.
  const waits = { "data-require-consent": true } as const;
  await routeSites(context, visualPackage, { [SITE]: { "/a/b": sitePage(SITE, waits), "/c": sitePage(SITE, waits) } });
  await page.goto(`${SITE}/a/b#controlvar-editor=${newTicket()}`, { waitUntil: "load" });
  await panelOpened(await panelFrame(page));
  expect(editor.exchanges().length, "exchanges").toBe(1);
  return { editor, calls: editor.sessionCalls().length };
}

/** Lets the panel in a frame of `page` hydrate and finish whatever it starts. */
async function settled(page: Page, frame: Frame): Promise<void> {
  await expect(frame.getByTestId("visual-editor-panel-ready")).toBeVisible();
  await frame.evaluate(() => new Promise((resolve) => setTimeout(resolve, 0)));
  await page.waitForLoadState("networkidle");
}

async function expectNothingStarted(arm: string, page: Page, frame: Frame, opened: Opened): Promise<void> {
  await settled(page, frame);
  const calls = opened.editor.sessionCalls().length - opened.calls;
  expect(calls, `${arm}: session calls ${calls} != 0`).toBe(0);
  expect(await storesOf(frame), `${arm}: panel stores`).toEqual(EMPTY_STORES);
}

async function popupFrom(page: Page, path: string): Promise<Page> {
  const [popup] = await Promise.all([
    page.waitForEvent("popup"),
    page.evaluate((url) => {
      window.open(url);
    }, path),
  ]);
  await popup.waitForLoadState("load");
  return popup;
}

test.describe("after the editor opened", () => {
  test("the editor tab reloaded: the page says the editor closed, and the panel opened in it again starts nothing", async ({
    page,
    context,
    visualPackage,
  }) => {
    const opened = await openEditor(page, context, visualPackage);
    await page.reload({ waitUntil: "load" });
    await expect(page.getByRole("alert")).toHaveText(RELOAD_TEXT);
    await expect(page.locator(FRAME_SELECTOR)).toHaveCount(0);
    expect(await storageKeys(page), "the page's keys after the reload").toEqual([]);
    await expectNothingStarted("reload", page, await framePanel(page), opened);
  });

  test("a site window opened from the editor tab starts nothing in a panel it frames", async ({
    page,
    context,
    visualPackage,
  }) => {
    const opened = await openEditor(page, context, visualPackage);
    const popup = await popupFrom(page, "/c");
    await expectNothingStarted("popup", popup, await framePanel(popup), opened);
  });

  test("a site window that drops its link to the editor tab first starts nothing in a panel it frames", async ({
    page,
    context,
    visualPackage,
  }) => {
    const opened = await openEditor(page, context, visualPackage);
    const popup = await popupFrom(page, "/c");
    await popup.evaluate(() => {
      (window as unknown as { opener: Window | null }).opener = null;
    });
    await expectNothingStarted("dropped link", popup, await framePanel(popup), opened);
  });

  test("a site window reloaded after the editor tab closed starts nothing in a panel it frames", async ({
    page,
    context,
    visualPackage,
  }) => {
    const opened = await openEditor(page, context, visualPackage);
    const popup = await popupFrom(page, "/c");
    await page.close();
    await popup.reload({ waitUntil: "load" });
    await expectNothingStarted("tab closed", popup, await framePanel(popup), opened);
  });
});
