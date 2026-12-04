/**
 * The visual editor's panel keeps its session in memory only (#1545): through
 * the exchange, a later read of the session and a pick, nothing is written to
 * localStorage, sessionStorage or a cookie, and no panel file names a browser
 * store at all. The browser specs (tests/e2e/runtime/editor) check the same
 * in each browser, IndexedDB and Cache Storage included.
 */
import fs from "fs";
import path from "path";
import React from "react";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { PanelApp } from "@/visual-editor/PanelApp";
import { claimMessage, makeEnv, message, sessionBody, SITE, type Answer } from "./panel-env";
import { designEnv, designSession, goTo, openPanel, settle } from "./panel-design-env";

const SRC = path.join(__dirname, "..", "..");
const PANEL_DIRS = [path.join(SRC, "visual-editor"), path.join(SRC, "pages", "visual-editor")];
const STORES = /\b(localStorage|sessionStorage|indexedDB|caches|cookie|opener)\b/;

function files(dir: string): string[] {
  return fs.readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) return files(full);
    return /\.tsx?$/.test(entry.name) ? [full] : [];
  });
}

function cookies(): string {
  return document.cookie;
}

beforeEach(() => {
  window.localStorage.clear();
  window.sessionStorage.clear();
});

it("keeps nothing in the browser's storage through the exchange, a read and a pick", async () => {
  const opened: Answer = { status: 201, body: sessionBody() };
  const t = makeEnv((call) => (call.method === "POST" ? opened : { status: 200, body: sessionBody() }));
  render(<PanelApp env={t.env} />);
  act(() => {
    t.self.dispatchEvent(message(claimMessage(), SITE, t.parent));
  });
  await waitFor(() => expect(screen.getByRole("heading", { name: /^Editing: / })).toBeInTheDocument());
  await act(async () => {
    t.self.dispatchEvent(new Event("focus"));
    for (let i = 0; i < 5; i += 1) await Promise.resolve();
  });
  act(() => {
    t.self.dispatchEvent(
      message(
        {
          cv: 1,
          type: "picked",
          selector: "#add-to-cart",
          matches: 1,
          tag: "button",
          text: "Add to cart",
          text_only: true,
          attributes: {},
          styles: {},
          in_picture: false,
        },
        SITE,
        t.parent,
      ),
    );
  });
  expect(t.calls.map((call) => `${call.method} ${call.path}`)).toEqual([
    "POST /api/v1/visual-editor/sessions",
    "GET /api/v1/visual-editor/sessions/current",
  ]);
  const stored = {
    localStorage: Object.keys({ ...window.localStorage }),
    sessionStorage: Object.keys({ ...window.sessionStorage }),
    cookie: cookies(),
  };
  expect(stored).toEqual({ localStorage: [], sessionStorage: [], cookie: "" });
});

it("calls no storage API through an edit, an undo and a save", async () => {
  const opened = sessionBody({
    expires_at: "2099-01-01T00:00:00Z",
    experiment: {
      id: "0d9c2b8e-7f3a-4c5b-9a1e-2f6d8c4b3a10",
      name: "Homepage headline",
      pages: [],
      variants: [
        { id: "v-control", name: "Control", is_control: true, traffic_allocation: 50, visual_changes: null },
        { id: "v-b", name: "Variant B", is_control: false, traffic_allocation: 50, visual_changes: null },
      ],
    },
  });
  const t = makeEnv((call) => (call.method === "POST" ? { status: 201, body: opened } : { status: 200, body: opened }));
  t.env.trustedClick = (event) => event.type === "click";
  const proto = Object.getPrototypeOf(window.localStorage) as Storage;
  const used: string[] = [];
  const spies = (["getItem", "setItem", "removeItem", "key", "clear"] as const).map((name) =>
    jest.spyOn(proto, name).mockImplementation(function (this: Storage, ...args: unknown[]) {
      used.push(`${this === window.localStorage ? "localStorage" : "sessionStorage"}.${name}`);
      return null as never;
    }),
  );
  const cookie = jest.spyOn(document, "cookie", "set").mockImplementation(() => {
    used.push("document.cookie");
  });
  try {
    render(<PanelApp env={t.env} />);
    act(() => {
      t.self.dispatchEvent(message(claimMessage(), SITE, t.parent));
    });
    await waitFor(() => expect(screen.getByRole("heading", { name: /^Editing: / })).toBeInTheDocument());
    act(() => {
      t.self.dispatchEvent(
        message(
          { cv: 1, type: "picked", selector: "h1", matches: 1, tag: "h1", text: "Sale", text_only: true, attributes: {}, styles: {}, in_picture: false },
          SITE,
          t.parent,
        ),
      );
    });
    fireEvent.click(screen.getByRole("button", { name: "Hide" }));
    fireEvent.click(screen.getByRole("button", { name: "Undo" }));
    fireEvent.click(screen.getByRole("button", { name: "Redo" }));
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await act(async () => {
      for (let i = 0; i < 10; i += 1) await Promise.resolve();
    });
    expect(t.calls.filter((call) => call.method === "PUT")).toHaveLength(1);
    expect(used).toEqual([]);
  } finally {
    for (const spy of spies) spy.mockRestore();
    cookie.mockRestore();
  }
});

it("calls no storage API through the design steps' edits, reads and saves", async () => {
  const t = designEnv(designSession());
  const proto = Object.getPrototypeOf(window.localStorage) as Storage;
  const used: string[] = [];
  const spies = (["getItem", "setItem", "removeItem", "key", "clear"] as const).map((name) =>
    jest.spyOn(proto, name).mockImplementation(function (this: Storage, ...args: unknown[]) {
      used.push(`${this === window.localStorage ? "localStorage" : "sessionStorage"}.${name}`);
      return null as never;
    }),
  );
  const cookie = jest.spyOn(document, "cookie", "set").mockImplementation(() => {
    used.push("document.cookie");
  });
  try {
    await openPanel(t);
    // Who can join: a segment condition (the segments read), then a detail, then Save.
    goTo("Who can join");
    fireEvent.click(screen.getAllByTestId("add-group")[0]);
    fireEvent.change(screen.getByLabelText(/condition 1 detail$/), { target: { value: "segment" } });
    await settle();
    fireEvent.change(screen.getByLabelText(/condition 1 detail$/), { target: { value: "web_device" } });
    fireEvent.change(screen.getByLabelText(/condition 1 value$/), { target: { value: "phone" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await settle();
    // Split: the groups read, a share, a save.
    goTo("Split");
    await settle();
    fireEvent.change(screen.getByLabelText("Control: share of visitors (%)"), { target: { value: "40" } });
    fireEvent.change(screen.getByLabelText("Variant B: share of visitors (%)"), { target: { value: "60" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await settle();
    // Metrics: an event the site sends, a save; then Start.
    goTo("Metrics");
    fireEvent.change(screen.getByLabelText("An event your site already sends"), { target: { value: "signup" } });
    fireEvent.submit(screen.getByLabelText("An event your site already sends").closest("form") as HTMLFormElement);
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await settle();
    goTo("Start");
    await settle();
    expect(t.calls.map((call) => `${call.method} ${call.path}`)).toEqual([
      "POST /api/v1/visual-editor/sessions",
      "GET /api/v1/visual-editor/sessions/current/segments",
      "PATCH /api/v1/visual-editor/sessions/current/experiment",
      "GET /api/v1/visual-editor/sessions/current/exclusion-groups",
      "PATCH /api/v1/visual-editor/sessions/current/experiment",
      "PATCH /api/v1/visual-editor/sessions/current/experiment",
    ]);
    expect(used).toEqual([]);
  } finally {
    for (const spy of spies) spy.mockRestore();
    cookie.mockRestore();
  }
});

it("no panel file names a browser store", () => {
  const all = PANEL_DIRS.flatMap((dir) => files(dir));
  expect(all.length).toBeGreaterThan(5);
  const naming = all
    .filter((file) => STORES.test(fs.readFileSync(file, "utf8")))
    .map((file) => path.relative(SRC, file));
  expect(naming).toEqual([]);
  // The pattern finds what it is for.
  expect(STORES.test("window.sessionStorage.setItem(k, v)")).toBe(true);
  expect(STORES.test('rel="noopener noreferrer"')).toBe(false);
});
