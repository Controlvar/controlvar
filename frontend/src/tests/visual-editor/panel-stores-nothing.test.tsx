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
import { act, render, screen, waitFor } from "@testing-library/react";
import { PanelApp } from "@/visual-editor/PanelApp";
import { claimMessage, makeEnv, message, sessionBody, SITE, type Answer } from "./panel-env";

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
