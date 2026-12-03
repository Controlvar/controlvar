/**
 * Picking in the visual editor panel (#1545): its controls post `mode`,
 * `outline`, `highlight` and `close` to the page; the page's `picked` and
 * `outline_result` only fill the panel ("Picked: Button 'Add to cart'. [Use
 * this click] [Pick again]"); a pick from the page outline moves focus to
 * [Use this click]; and nothing in the flow calls a write route.
 */
import React from "react";
import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { PanelApp } from "@/visual-editor/PanelApp";
import { pickedFrom } from "@/visual-editor/controller";
import { PANEL_SENDS } from "@/visual-editor/messages";
import { describePick } from "@/visual-editor/texts";
import {
  claimMessage,
  count,
  makeEnv,
  message,
  postedOfType,
  sessionBody,
  SITE,
  type Answer,
  type Call,
  type TestEnv,
} from "./panel-env";

const opened: Answer = { status: 201, body: sessionBody() };

const BUTTON_PICK = {
  selector: "main > section:nth-of-type(2) > button",
  matches: 1,
  tag: "button",
  text: "Add to cart",
  text_only: true,
  attributes: { type: "button" },
  styles: { color: "rgb(0, 0, 0)" },
  in_picture: false,
};
const HEADING_PICK = { ...BUTTON_PICK, selector: "h1", tag: "h1", text: "Spring sale", attributes: {} };

function deliver(t: TestEnv, data: unknown): void {
  act(() => {
    t.self.dispatchEvent(message(data, SITE, t.parent));
  });
}

async function openPanel(t: TestEnv): Promise<void> {
  render(<PanelApp env={t.env} />);
  deliver(t, claimMessage());
  await waitFor(() => expect(screen.getByRole("heading", { name: /^Editing: / })).toBeInTheDocument());
}

/** The panel's calls that write: anything but the exchange and the session read. */
function writes(calls: Call[]): Call[] {
  return calls.filter((call) => call.method !== "GET" && !(call.method === "POST" && call.path === "/api/v1/visual-editor/sessions"));
}

/** What the panel posted after `hello`, as [type, payload, targetOrigin]. */
function postedAfterHello(t: TestEnv): [string, Record<string, unknown>, string][] {
  return t.parent.posted.slice(1).map(({ message: sent, targetOrigin }) => {
    const { cv, type, ...payload } = sent as Record<string, unknown>;
    expect(cv).toBe(1);
    return [type as string, payload, targetOrigin];
  });
}

describe("picking on the page", () => {
  it("puts the page in pick mode, shows the pick, and keeps focus in the page", async () => {
    const user = userEvent.setup();
    const t = makeEnv(() => opened);
    await openPanel(t);
    await user.click(screen.getByRole("button", { name: "Pick an element on the page" }));
    expect(screen.getByRole("status")).toHaveTextContent("Click an element on your page to pick it.");
    const before = document.activeElement;
    deliver(t, { cv: 1, type: "picked", ...BUTTON_PICK });
    expect(screen.getByRole("status").textContent).toBe("Picked: Button 'Add to cart'.");
    expect(screen.getByRole("button", { name: "Use this click" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Pick again" })).toBeInTheDocument();
    expect(document.activeElement).toBe(before);
    expect(postedAfterHello(t)).toEqual([
      ["ready", {}, SITE],
      ["preview", { changes: [] }, SITE],
      ["mode", { mode: "pick" }, SITE],
    ]);
  });

  it("[Use this click] only fills the panel; [Pick again] picks again; [Stop picking] stops", async () => {
    const user = userEvent.setup();
    const t = makeEnv(() => opened);
    await openPanel(t);
    await user.click(screen.getByRole("button", { name: "Pick an element on the page" }));
    deliver(t, { cv: 1, type: "picked", ...BUTTON_PICK });
    await user.click(screen.getByRole("button", { name: "Use this click" }));
    expect(screen.getByText("Chosen: Button 'Add to cart'. Nothing is saved yet.")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Pick again" }));
    await user.click(screen.getByRole("button", { name: "Stop picking" }));
    expect(postedAfterHello(t).map(([type, payload]) => [type, payload])).toEqual([
      ["ready", {}],
      ["preview", { changes: [] }],
      ["mode", { mode: "pick" }],
      ["mode", { mode: "pick" }],
      ["mode", { mode: "interact" }],
    ]);
    count("writes", writes(t.calls).length, 0);
  });
});

describe("picking by keyboard through the page outline", () => {
  it("asks for the outline, outlines each item it reaches, and moves focus to [Use this click] after a pick", async () => {
    const user = userEvent.setup();
    const t = makeEnv(() => opened);
    await openPanel(t);
    screen.getByRole("button", { name: "Page outline" }).focus();
    await user.keyboard("{Enter}");
    expect(postedOfType(t.parent, "outline")).toEqual([{ message: { cv: 1, type: "outline" }, targetOrigin: SITE }]);
    deliver(t, { cv: 1, type: "outline_result", items: [HEADING_PICK, BUTTON_PICK, { selector: "x" }] });
    const list = screen.getByRole("list", { name: "Elements on the page" });
    expect(Array.from(list.querySelectorAll("button")).map((item) => item.textContent)).toEqual([
      "Heading 'Spring sale'",
      "Button 'Add to cart'",
    ]);
    await user.tab();
    await user.tab();
    expect(document.activeElement).toHaveTextContent("Button 'Add to cart'");
    await user.keyboard("{Enter}");
    expect(screen.getByRole("status").textContent).toBe("Picked: Button 'Add to cart'.");
    expect(document.activeElement).toBe(screen.getByRole("button", { name: "Use this click" }));
    expect(postedOfType(t.parent, "highlight").map((post) => (post.message as { selector: unknown }).selector)).toEqual([
      "h1",
      BUTTON_PICK.selector,
      BUTTON_PICK.selector,
    ]);
    count("writes", writes(t.calls).length, 0);
  });

  it("says when the page has nothing to pick", async () => {
    const t = makeEnv(() => opened);
    await openPanel(t);
    deliver(t, { cv: 1, type: "outline_result", items: [] });
    expect(screen.getByText("No elements to pick were found on this page.")).toBeInTheDocument();
  });
});

describe("closing", () => {
  it("[Close the editor] asks the page to take the panel off", async () => {
    const user = userEvent.setup();
    const t = makeEnv(() => opened);
    await openPanel(t);
    await user.click(screen.getByRole("button", { name: "Close the editor" }));
    expect(postedOfType(t.parent, "close")).toEqual([{ message: { cv: 1, type: "close" }, targetOrigin: SITE }]);
    expect(screen.getByRole("status")).toHaveTextContent("You closed the visual editor.");
    count("writes", writes(t.calls).length, 0);
  });
});

describe("the whole flow", () => {
  it("posts only the types the panel sends, to the page's exact origin, and calls no write route", async () => {
    const user = userEvent.setup();
    const t = makeEnv((call) => (call.method === "POST" ? opened : { status: 200, body: sessionBody() }));
    await openPanel(t);
    await user.click(screen.getByRole("button", { name: "Pick an element on the page" }));
    deliver(t, { cv: 1, type: "picked", ...BUTTON_PICK });
    await user.click(screen.getByRole("button", { name: "Use this click" }));
    await user.click(screen.getByRole("button", { name: "Page outline" }));
    deliver(t, { cv: 1, type: "outline_result", items: [HEADING_PICK] });
    await user.click(screen.getByRole("button", { name: "Heading 'Spring sale'" }));
    await user.click(screen.getByRole("button", { name: "Use this click" }));
    deliver(t, { cv: 1, type: "navigated" });
    await act(async () => {
      t.self.dispatchEvent(new Event("focus"));
      for (let i = 0; i < 5; i += 1) await Promise.resolve();
    });
    await user.click(screen.getByRole("button", { name: "Close the editor" }));
    const types = new Set(t.parent.posted.map((post) => (post.message as { type: string }).type));
    expect(Array.from(types).sort()).toEqual([...PANEL_SENDS].sort());
    for (const post of t.parent.posted.slice(1)) expect(post.targetOrigin).toBe(SITE);
    count("writes", writes(t.calls).length, 0);
    expect(t.calls.map((call) => `${call.method} ${call.path}`)).toEqual([
      "POST /api/v1/visual-editor/sessions",
      "GET /api/v1/visual-editor/sessions/current",
    ]);
  });
});

describe("what the page reports", () => {
  it("is taken only in its exact shape", () => {
    expect(pickedFrom(BUTTON_PICK)).toBe(BUTTON_PICK);
    for (const bad of [
      null,
      [],
      { ...BUTTON_PICK, selector: "" },
      { ...BUTTON_PICK, selector: "x".repeat(2001) },
      { ...BUTTON_PICK, matches: 1.5 },
      { ...BUTTON_PICK, tag: "<b>" },
      { ...BUTTON_PICK, text: 7 },
      { ...BUTTON_PICK, text_only: "yes" },
      { ...BUTTON_PICK, attributes: { a: 1 } },
      { ...BUTTON_PICK, styles: null },
    ]) {
      expect(pickedFrom(bad)).toBeNull();
    }
  });

  it("is named by its kind and text", () => {
    expect(describePick(BUTTON_PICK)).toBe("Button 'Add to cart'");
    expect(describePick({ tag: "a", text: "", attributes: { "aria-label": "Help" } })).toBe("Link 'Help'");
    expect(describePick({ tag: "img", text: "", attributes: { alt: "Socks" } })).toBe("Image 'Socks'");
    expect(describePick({ tag: "input", text: "", attributes: { type: "submit" } })).toBe("Button");
    expect(describePick({ tag: "div", text: "x".repeat(80), attributes: {} })).toBe(`Element <div> '${"x".repeat(59)}…'`);
  });
});
