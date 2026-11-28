import { html, newTicket } from "../editor";
import { expect, test } from "../runtime.fixture";
import { abortOthers, panelFrame, routeEditor, routeSites, SECOND, SITE, sitePage } from "./panel";

/**
 * The visual editor opens only directly in the page (#1545). A page on one
 * of the experiment's sites (SITE), opened with an editor link inside a frame
 * of another page (SECOND), frames the panel: the panel says it did not open
 * and makes no exchange. All three origins are http, as WebKit needs.
 */

test("inside another page's frame, the panel does not open and makes no exchange", async ({ page, context, visualPackage }) => {
  await abortOthers(context);
  const editor = await routeEditor(context);
  const ticket = newTicket();
  const sites = await routeSites(context, visualPackage, {
    [SITE]: { "/a/b": sitePage(SITE) },
    [SECOND]: { "/top": html("", `<iframe title="the listed page" src="${SITE}/a/b#controlvar-editor=${ticket}"></iframe>`) },
  });
  await page.goto(`${SECOND}/top`, { waitUntil: "load" });
  const frame = await panelFrame(page);
  await expect(frame.getByTestId("visual-editor-panel-ready")).toBeVisible();
  await expect.poll(() => sites.claims().length, { message: "claims from the listed page" }).toBe(1);
  await frame.evaluate(() => new Promise((resolve) => setTimeout(resolve, 0)));
  await page.waitForLoadState("networkidle");
  const calls = editor.exchanges().length;
  expect(calls, `nested: exchange calls ${calls} != 0`).toBe(0);
  await expect(frame.getByRole("heading", { name: "The visual editor did not open" })).toBeVisible();
  await expect(frame.getByRole("status")).toHaveText(
    "The visual editor opens only directly in your page, not inside another page's frame. Open the editor again from the experiment's page in Controlvar.",
  );
});
