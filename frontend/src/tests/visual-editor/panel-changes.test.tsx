/**
 * The visual editor panel's page changes (#1545): the variant to change, the
 * actions a pick offers, the list of changes with Undo and Redo, the page's
 * preview of that list and what it reports, Save, and the session's end.
 *
 * Saving is checked here with a stand-in for the browser's own click check
 * (`trustedClick`), which jsdom cannot give; the browser specs click the
 * real Save button. Every write is counted: one Save click is exactly one
 * PUT of the chosen variant's whole list, and nothing else writes.
 */
import fs from "fs";
import path from "path";
import React from "react";
import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import axe from "axe-core";
import { PanelApp } from "@/visual-editor/PanelApp";
import { browserEnv, WARNING_MS } from "@/visual-editor/controller";
import { hostOfOrigin, matchesPage } from "@/visual-editor/changes";
import { sendToPage } from "@/visual-editor/messages";
import {
  claimMessage,
  count,
  fakeWindow,
  makeEnv,
  message,
  postedOfType,
  sessionBody,
  SITE,
  type Answer,
  type Call,
  type Script,
  type TestEnv,
} from "./panel-env";

const PAGES = [{ match: "prefix", url: `${SITE}/shop/` }];
const HIDE_PROMO = { op: "hide", selector: ".promo" };

function variants(bChanges: unknown[] | null, ids = ["v-control", "v-b"]) {
  return [
    { id: ids[0], name: "Control", is_control: true, traffic_allocation: 50, visual_changes: null },
    {
      id: ids[1],
      name: "Variant B",
      is_control: false,
      traffic_allocation: 50,
      visual_changes: bChanges === null ? null : { version: 1, changes: bChanges },
    },
  ];
}

function session(bChanges: unknown[] | null = [HIDE_PROMO], ids?: string[], expiresAt = "2099-01-01T00:00:00Z") {
  return sessionBody({
    expires_at: expiresAt,
    experiment: {
      id: "0d9c2b8e-7f3a-4c5b-9a1e-2f6d8c4b3a10",
      name: "Homepage headline",
      pages: PAGES,
      design_etag: "e".repeat(64),
      variants: variants(bChanges, ids),
    },
  });
}

const HEADING = { selector: "main > h1", matches: 1, tag: "h1", text: "Spring sale", text_only: true, attributes: {}, styles: { "background-color": "rgb(255, 255, 255)" }, in_picture: false };
const BUTTON = { ...HEADING, selector: "#buy", tag: "button", text: "Add to cart", attributes: { "aria-label": "Add socks to cart" } };
const IMAGE = { ...HEADING, selector: "#bag", tag: "img", text: "", text_only: false, attributes: { alt: "Bag" } };
const LINK = { ...HEADING, selector: "#help", tag: "a", text: "Help" };

/** The browser's check, minus what jsdom cannot give (the browser's trust, and the click's window): a click. */
const clickCheck = (event: Event) => event.type === "click";

function env(script: Script, options: { trusted?: (event: Event) => boolean } = {}): TestEnv {
  const t = makeEnv(script);
  t.env.trustedClick = options.trusted ?? clickCheck;
  return t;
}

/** The API: the exchange opens `opened`; each save answers with `save(call, n)`. */
function api(opened: Record<string, unknown>, save?: (call: Call, n: number) => Answer | undefined): Script {
  let saves = 0;
  return (call) => {
    if (call.method === "POST") return { status: 201, body: opened };
    if (call.method === "PUT") return save ? save(call, saves++) : { status: 200, body: opened };
    return { status: 200, body: opened };
  };
}

function deliver(t: TestEnv, data: unknown, origin = SITE): void {
  act(() => {
    t.self.dispatchEvent(message(data, origin, t.parent));
  });
}

async function settle(): Promise<void> {
  await act(async () => {
    for (let i = 0; i < 10; i += 1) await Promise.resolve();
  });
}

async function open(t: TestEnv): Promise<void> {
  render(<PanelApp env={t.env} />);
  deliver(t, claimMessage());
  await waitFor(() => expect(screen.getByRole("heading", { name: /^Editing: / })).toBeInTheDocument());
}

const writes = (calls: Call[]) => calls.filter((call) => call.method === "PUT");
const previews = (t: TestEnv) => postedOfType(t.parent, "preview").map((post) => (post.message as { changes: unknown }).changes);
const lastPreview = (t: TestEnv) => previews(t)[previews(t).length - 1];
const changeWords = () =>
  within(screen.getByRole("list", { name: /^Page changes: / }))
    .getAllByRole("listitem")
    .map((li) => li.querySelector("span")?.textContent);
const saveButton = () => screen.getByRole("button", { name: "Save" });
const pick = (t: TestEnv, picked: Record<string, unknown>) => deliver(t, { cv: 1, type: "picked", ...picked });
const action = (name: string) => fireEvent.click(screen.getByRole("button", { name }));
const type = (label: string, value: string) => fireEvent.change(screen.getByLabelText(label), { target: { value } });

describe("the step", () => {
  it("chooses the first variant that is not the control, lists its changes, and previews them after ready", async () => {
    const t = env(api(session()));
    await open(t);
    expect((screen.getByLabelText("Variant") as HTMLSelectElement).value).toBe("v-b");
    expect(changeWords()).toEqual(["Hidden"]);
    expect(screen.getByTestId("visual-editor-save-status")).toHaveTextContent("All changes saved");
    const types = t.parent.posted.slice(1).map((post) => (post.message as { type: string }).type);
    expect(types.slice(0, 2)).toEqual(["ready", "preview"]);
    expect(lastPreview(t)).toEqual([HIDE_PROMO]);
  });

  it("on the control: its line, no actions, no Save, and the page as it is", async () => {
    const t = env(api(session()));
    await open(t);
    fireEvent.change(screen.getByLabelText("Variant"), { target: { value: "v-control" } });
    expect(screen.getByText("The control is your page as it is. Choose a variant to change it.")).toBeInTheDocument();
    pick(t, HEADING);
    expect(screen.queryByRole("group", { name: "Change this element" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Save" })).toBeNull();
    expect(lastPreview(t)).toEqual([]);
  });
});

describe("the actions a pick offers", () => {
  it("only those that fit: no image or link action for a heading", async () => {
    const t = env(api(session([])));
    await open(t);
    pick(t, HEADING);
    const names = within(screen.getByRole("group", { name: "Change this element" }))
      .getAllByRole("button")
      .map((b) => b.textContent);
    expect(names).toEqual(["Edit text", "Style", "Hide"]);
  });

  it("Edit text builds exactly its change, and the preview carries it", async () => {
    const t = env(api(session([])));
    await open(t);
    pick(t, HEADING);
    action("Edit text");
    expect((screen.getByLabelText("Text") as HTMLInputElement).value).toBe("Spring sale");
    type("Text", "Free shipping today");
    expect(lastPreview(t)).toEqual([{ op: "set_text", selector: "main > h1", text: "Free shipping today" }]);
    expect(changeWords()).toEqual(["Text: 'Free shipping today'"]);
  });

  it("Edit text on an element named by a label changes the label too, and says so", async () => {
    const t = env(api(session([])));
    await open(t);
    pick(t, BUTTON);
    action("Edit text");
    type("Text", "Buy now");
    const sent = lastPreview(t) as unknown[];
    count("changes", sent.length, 2);
    expect(sent).toEqual([
      { op: "set_text", selector: "#buy", text: "Buy now" },
      { op: "set_attribute", selector: "#buy", name: "aria-label", value: "Buy now" },
    ]);
    expect(screen.getByText("Its label for screen readers changes to the same text.")).toBeInTheDocument();
  });

  it("an element holding other parts: the parts text, and no text field", async () => {
    const t = env(api(session([])));
    await open(t);
    pick(t, { ...HEADING, text_only: false });
    action("Edit text");
    expect(
      screen.getByText("This contains other parts (a link, an icon). Changing its text would remove them. Pick the text inside it instead."),
    ).toBeInTheDocument();
    expect(screen.queryByLabelText("Text")).toBeNull();
  });

  it("an element several match: no action, and why", async () => {
    const t = env(api(session([])));
    await open(t);
    pick(t, { ...HEADING, matches: 3 });
    expect(screen.getByText("This element cannot be told apart from others on the page. Pick another.")).toBeInTheDocument();
    expect(screen.queryByRole("group", { name: "Change this element" })).toBeNull();
  });

  it("Replace image needs a description or decorative before Save; decorative is an empty description", async () => {
    const t = env(api(session([])));
    await open(t);
    pick(t, IMAGE);
    action("Replace image");
    type("Image address", "https://cdn.shop.example/spring.jpg");
    expect(lastPreview(t)).toEqual([{ op: "set_image", selector: "#bag", src: "https://cdn.shop.example/spring.jpg", alt: null }]);
    if (!(saveButton() as HTMLButtonElement).disabled) throw new Error("Save is enabled for an image with no description");
    expect(screen.getByText("Describe the image for people who cannot see it, or mark it as decorative.")).toBeInTheDocument();
    type("Image description", "Spring sale");
    expect(lastPreview(t)).toEqual([{ op: "set_image", selector: "#bag", src: "https://cdn.shop.example/spring.jpg", alt: "Spring sale" }]);
    expect(saveButton()).toBeEnabled();
    fireEvent.click(screen.getByLabelText("Decorative image (no description)"));
    expect(lastPreview(t)).toEqual([{ op: "set_image", selector: "#bag", src: "https://cdn.shop.example/spring.jpg", alt: "" }]);
    expect(saveButton()).toBeEnabled();
  });

  it("Change link and Hide build exactly their changes", async () => {
    const t = env(api(session([])));
    await open(t);
    pick(t, LINK);
    action("Change link");
    type("Link address", "https://shop.example/sale");
    action("Hide");
    expect(lastPreview(t)).toEqual([
      { op: "set_attribute", selector: "#help", name: "href", value: "https://shop.example/sale" },
      { op: "hide", selector: "#help" },
    ]);
  });

  it("Style builds one change of the fields that have a value", async () => {
    const t = env(api(session([])));
    await open(t);
    pick(t, HEADING);
    action("Style");
    type("Colour", "#0b7a3e");
    type("Size", "18px");
    type("Alignment", "center");
    type("Spacing", "8px");
    expect(lastPreview(t)).toEqual([
      { op: "set_style", selector: "main > h1", styles: { color: "#0b7a3e", "font-size": "18px", "text-align": "center", padding: "8px" } },
    ]);
  });
});

describe("the contrast check", () => {
  async function colour(value: string, background = "rgb(255, 255, 255)") {
    const t = env(api(session([])));
    await open(t);
    pick(t, { ...HEADING, styles: { "background-color": background } });
    action("Style");
    type("Colour", value);
    return screen.queryByTestId("visual-editor-contrast");
  }

  it("warns at 4.4:1", async () => {
    const warned = (await colour("#787878")) === null ? 0 : 1;
    if (warned !== 1) throw new Error(`4.4:1 warned ${warned} != 1`);
    expect(screen.getByTestId("visual-editor-contrast")).toHaveTextContent("Low contrast: 4.4:1.");
  });

  it("does not warn at 4.6:1", async () => {
    expect(await colour("#757575")).toBeNull();
  });

  it("checks nothing against a transparent background, and says so", async () => {
    expect(await colour("#787878", "rgba(0, 0, 0, 0)")).toBeNull();
    expect(screen.getByText("The background colour could not be read, so the contrast is not checked.")).toBeInTheDocument();
  });
});

describe("Undo, Redo and the variant switcher", () => {
  it("Undo and Redo give back each list exactly, each with one preview", async () => {
    const t = env(api(session([])));
    await open(t);
    pick(t, HEADING);
    action("Hide");
    const afterHide = lastPreview(t);
    let before = previews(t).length;
    action("Undo");
    count("previews", previews(t).length - before, 1);
    expect(lastPreview(t)).toEqual([]);
    before = previews(t).length;
    action("Redo");
    count("previews", previews(t).length - before, 1);
    expect(lastPreview(t)).toEqual(afterHide);
  });

  it("typing in a field is one step to undo", async () => {
    const t = env(api(session([])));
    await open(t);
    pick(t, HEADING);
    action("Edit text");
    type("Text", "F");
    type("Text", "Fr");
    type("Text", "Free");
    action("Undo");
    expect(lastPreview(t)).toEqual([]);
  });

  it("Redo keeps Undo's history, and a new edit after Undo ends Redo", async () => {
    const t = env(api(session([])));
    await open(t);
    pick(t, HEADING);
    action("Hide");
    pick(t, LINK);
    action("Hide");
    const both = lastPreview(t);
    action("Undo");
    action("Redo");
    expect(lastPreview(t)).toEqual(both);
    action("Undo");
    expect(lastPreview(t)).toEqual([{ op: "hide", selector: "main > h1" }]);
    pick(t, BUTTON);
    action("Hide");
    expect(screen.getByRole("button", { name: "Redo" })).toBeDisabled();
  });

  it("switching variants previews the chosen one's list", async () => {
    const t = env(api(session()));
    await open(t);
    fireEvent.change(screen.getByLabelText("Variant"), { target: { value: "v-control" } });
    expect(lastPreview(t)).toEqual([]);
    fireEvent.change(screen.getByLabelText("Variant"), { target: { value: "v-b" } });
    expect(lastPreview(t)).toEqual([HIDE_PROMO]);
  });

  it("the page's change of address previews the list again", async () => {
    const t = env(api(session()));
    await open(t);
    const before = previews(t).length;
    deliver(t, { cv: 1, type: "navigated" });
    count("previews", previews(t).length - before, 1);
  });
});

describe("what the page made of the preview", () => {
  const twoChanges = [HIDE_PROMO, { op: "set_text", selector: "#gone", text: "x" }];

  it("a change not found says so, with Pick it again and Remove; one the page refused says it did not show", async () => {
    const t = env(api(session([...twoChanges, { op: "hide", selector: ".two" }])));
    await open(t);
    deliver(t, {
      cv: 1,
      type: "applied",
      report: { path: "/shop/socks", results: [{ index: 0, outcome: "applied" }, { index: 1, outcome: "not_found" }, { index: 2, outcome: "ambiguous" }] },
    });
    const items = within(screen.getByRole("list", { name: /^Page changes: / })).getAllByRole("listitem");
    expect(items[0]).not.toHaveTextContent("Not found");
    expect(items[1]).toHaveTextContent("Not found on this page. The page may have changed since this change was made.");
    expect(within(items[1]).getByRole("button", { name: "Pick it again" })).toBeInTheDocument();
    expect(within(items[1]).getByRole("button", { name: /^Remove/ })).toBeInTheDocument();
    expect(items[2]).toHaveTextContent("The page did not show this change.");
  });

  it("Pick it again puts the page in pick mode, and the pick moves that change to the new element", async () => {
    const t = env(api(session(twoChanges)));
    await open(t);
    deliver(t, { cv: 1, type: "applied", report: { path: "/shop", results: [{ index: 0, outcome: "applied" }, { index: 1, outcome: "not_found" }] } });
    fireEvent.click(screen.getByRole("button", { name: "Pick it again" }));
    expect(postedOfType(t.parent, "mode").map((post) => (post.message as { mode: string }).mode)).toEqual(["pick"]);
    pick(t, { ...HEADING, selector: "#found" });
    expect(lastPreview(t)).toEqual([HIDE_PROMO, { op: "set_text", selector: "#found", text: "x" }]);
  });

  it("a list the page refused whole marks each change", async () => {
    const t = env(api(session(twoChanges)));
    await open(t);
    deliver(t, { cv: 1, type: "applied", report: { path: "/shop", results: [{ index: null, outcome: "invalid" }] } });
    expect(screen.getAllByText("The page did not show this change.")).toHaveLength(2);
  });

  it("a report that is not exactly {path, results} fills nothing", async () => {
    const t = env(api(session(twoChanges)));
    await open(t);
    for (const report of [
      { path: "/shop", results: [{ index: 1, outcome: "not_found" }], selector: "#gone" },
      { path: "/shop", results: [{ index: 1, outcome: "not_found", selector: "#gone" }] },
      { path: "/shop", results: [{ index: 1, outcome: "gone" }] },
      [{ op: "set_text", applied: true }],
    ]) {
      deliver(t, { cv: 1, type: "applied", report });
    }
    deliver(t, { cv: 1, type: "applied", report: { path: "/shop", results: [] }, extra: 1 });
    expect(screen.queryByText(/Not found on this page/)).toBeNull();
    expect(screen.queryByText("Runs on this page")).toBeNull();
  });

  it("says whether the page is one of the experiment's pages, from the page's origin and its path", async () => {
    const t = env(api(session()));
    await open(t);
    deliver(t, { cv: 1, type: "applied", report: { path: "/shop/socks", results: [{ index: 0, outcome: "applied" }] } });
    expect(screen.getByText("Runs on this page")).toBeInTheDocument();
    deliver(t, { cv: 1, type: "applied", report: { path: "/blog", results: [{ index: 0, outcome: "applied" }] } });
    expect(
      screen.getByText("This page is not one of the experiment's pages, so visitors here would not see these changes."),
    ).toBeInTheDocument();
  });
});

describe("the page-match rule", () => {
  interface RuleVector {
    id: string;
    host: string;
    path: string;
    rule: { match: "exact" | "prefix"; url: string };
    matches: boolean;
  }
  const VECTORS = JSON.parse(
    fs.readFileSync(path.join(__dirname, "..", "..", "..", "..", "tests", "sdk-contract", "visual-changes-vectors.json"), "utf8"),
  ) as { page_rules: RuleVector[]; counts: { page_rules: number } };

  it("compares a bracketed host whole, as the page script does", () => {
    const page = { match: "exact" as const, url: "http://[::1]/a" };
    expect(matchesPage("[::1]:8080", "/a", page)).toBe(true);
    expect(matchesPage("[::2]:8080", "/a", page)).toBe(false);
    expect(hostOfOrigin("http://[::1]:3001")).toBe("[::1]:3001");
  });

  it("gets every page-rule vector's answer, host cases included, from the host and from an origin", () => {
    expect(VECTORS.page_rules).toHaveLength(VECTORS.counts.page_rules);
    expect(VECTORS.page_rules.length).toBe(20);
    const wrong = VECTORS.page_rules
      .filter((v) => matchesPage(v.host, v.path, v.rule) !== v.matches)
      .map((v) => v.id);
    expect(wrong).toEqual([]);
    const wrongFromOrigin = VECTORS.page_rules
      .filter((v) => matchesPage(hostOfOrigin(`https://${v.host}`) as string, v.path, v.rule) !== v.matches)
      .map((v) => v.id);
    expect(wrongFromOrigin).toEqual([]);
  });
});

describe("saving", () => {
  it("one Save click is exactly one PUT of the chosen variant's whole list, to its id", async () => {
    const t = env(api(session()));
    await open(t);
    pick(t, HEADING);
    action("Hide");
    fireEvent.click(saveButton());
    await settle();
    count("writes", writes(t.calls).length, 1);
    const [put] = writes(t.calls);
    expect(put.path).toBe("/api/v1/visual-editor/sessions/current/variants/v-b/changes");
    expect(put.body).toEqual({ version: 1, changes: [HIDE_PROMO, { op: "hide", selector: "main > h1" }] });
    expect(put.headers.Authorization).toMatch(/^Bearer /);
  });

  it("Enter in the last field saves once; a form submit with no click saves nothing", async () => {
    const user = userEvent.setup();
    const t = env(api(session([])));
    await open(t);
    pick(t, HEADING);
    action("Edit text");
    const field = screen.getByLabelText("Text");
    await user.clear(field);
    await user.type(field, "Buy{Enter}");
    await settle();
    count("Enter", writes(t.calls).length, 1);
    type("Text", "Buy now");
    act(() => {
      (field.closest("form") as HTMLFormElement).requestSubmit();
    });
    await settle();
    count("requestSubmit", writes(t.calls).length, 1);
  });

  it("the answer's new variant ids are used by the next save", async () => {
    let stored: unknown[] = [HIDE_PROMO];
    const t = env(
      api(session(), (call, n) => {
        const known = n === 0 ? "v-b" : "v-b-2";
        if (!call.path.endsWith(`/variants/${known}/changes`)) {
          return { status: 404, body: { detail: "This experiment has no variant with that id." } };
        }
        stored = (call.body as { changes: unknown[] }).changes;
        return { status: 200, body: session(stored, n === 0 ? ["v-control-2", "v-b-2"] : ["v-control-3", "v-b-3"]) };
      }),
    );
    await open(t);
    pick(t, HEADING);
    action("Hide");
    fireEvent.click(saveButton());
    await settle();
    expect(screen.getByTestId("visual-editor-save-status")).toHaveTextContent("All changes saved");
    action("Style");
    type("Colour", "#0b7a3e");
    fireEvent.click(saveButton());
    await settle();
    const second = writes(t.calls)[1];
    const status = second.path.endsWith("/variants/v-b-2/changes") ? 200 : 404;
    if (status !== 200) throw new Error(`second save: ${status} != 200`);
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("a 422 shows the API's words as written, takes focus, and the panel stays editable", async () => {
    const detail = [{ loc: ["body", "changes", 0, "selector"], msg: "Value error, A selector cannot contain { } ; \\ @ < or a comment.", type: "value_error" }];
    const t = env(api(session(), () => ({ status: 422, body: { detail } })));
    await open(t);
    pick(t, HEADING);
    action("Hide");
    fireEvent.click(saveButton());
    await settle();
    const alert = screen.getByRole("alert");
    if (!alert.textContent?.includes(detail[0].msg)) throw new Error("detail not shown");
    expect(alert.textContent).toBe(detail[0].msg);
    expect(document.activeElement).toBe(alert);
    expect(saveButton()).toBeEnabled();
  });

  it("no answer: the panel's words, the changes still here, and nothing sent again", async () => {
    jest.useFakeTimers();
    try {
      const t = env(api(session(), () => ({ status: 503 })));
      await open(t);
      pick(t, HEADING);
      action("Hide");
      fireEvent.click(saveButton());
      await settle();
      expect(screen.getByTestId("visual-editor-save-status")).toHaveTextContent(
        "Not saved: Controlvar could not be reached. Your changes are still here; save again to try once more.",
      );
      act(() => {
        jest.advanceTimersByTime(10 * 60 * 1000);
      });
      await settle();
      count("writes", writes(t.calls).length, 1);
      expect(changeWords()).toEqual(["Hidden", "Hidden"]);
    } finally {
      jest.useRealTimers();
    }
  });

  it.each([
    [400, "This experiment is no longer a draft, so the visual editor cannot change it."],
    [401, "The editor was opened again for this experiment, so this one has closed. Your saved changes are kept."],
    [403, "The visual editor accepts requests only from the Controlvar dashboard."],
    [404, "This experiment has no variant with that id."],
  ])("a %s turns the panel read-only: its words, nothing more sent, unsaved changes still on screen", async (status, detail) => {
    const t = env(api(session(), () => ({ status, body: { detail } })));
    await open(t);
    pick(t, HEADING);
    action("Edit text");
    type("Text", "Unsaved words");
    fireEvent.click(saveButton());
    await settle();
    const alert = screen.getByRole("alert");
    expect(alert.textContent).toBe(detail);
    expect(document.activeElement).toBe(alert);
    fireEvent.click(saveButton());
    for (const name of ["Hide", "Undo"]) fireEvent.click(screen.getByRole("button", { name }));
    await settle();
    count("writes", writes(t.calls).length - 1, 0);
    if (!(saveButton() as HTMLButtonElement).disabled) throw new Error(`Save enabled after ${status}`);
    expect((screen.getByLabelText("Text") as HTMLInputElement).value).toBe("Unsaved words");
    expect((screen.getByLabelText("Text") as HTMLInputElement).readOnly).toBe(true);
  });
});

describe("what never saves", () => {
  it("messages from the page, with full payloads, write nothing", async () => {
    const t = env(api(session()));
    await open(t);
    pick(t, HEADING);
    action("Hide");
    for (const data of [
      { cv: 1, type: "picked", ...HEADING },
      { cv: 1, type: "navigated" },
      { cv: 1, type: "applied", report: { path: "/shop", results: [{ index: 0, outcome: "applied" }] } },
      { cv: 1, type: "outline_result", items: [HEADING] },
      { cv: 1, type: "save", variant_id: "v-b", changes: [] },
    ]) {
      deliver(t, data);
    }
    await settle();
    count("writes", writes(t.calls).length, 0);
  });

  it("a click the browser did not make writes nothing", async () => {
    const t = env(api(session()), { trusted: browserEnv().trustedClick });
    await open(t);
    pick(t, HEADING);
    action("Hide");
    fireEvent.click(saveButton());
    await settle();
    count("writes", writes(t.calls).length, 0);
  });

  it("the browser check takes only a trusted click on this window", () => {
    const check = browserEnv().trustedClick as (event: Event) => boolean;
    if (check(new MouseEvent("click", { view: window }))) throw new Error("an untrusted click: true != false");
    expect(check(new Event("submit"))).toBe(false);
    expect(check(new KeyboardEvent("keydown", { key: "Enter" }))).toBe(false);
  });

  it("with no check at all, nothing is ever saved", async () => {
    const t = makeEnv(api(session()));
    await open(t);
    pick(t, HEADING);
    action("Hide");
    fireEvent.click(saveButton());
    await settle();
    count("writes", writes(t.calls).length, 0);
  });
});

describe("the session's end", () => {
  it("warns once, two minutes before, in an alert, without moving focus", async () => {
    jest.useFakeTimers({ now: new Date("2026-12-01T10:00:00Z") });
    try {
      const t = env(api(session([HIDE_PROMO], undefined, "2026-12-01T14:00:00Z")));
      await open(t);
      const before = document.activeElement;
      act(() => {
        jest.advanceTimersByTime(4 * 60 * 60 * 1000 - WARNING_MS - 1000);
      });
      expect(screen.queryByText(/ends in 2 minutes/)).toBeNull();
      act(() => {
        jest.advanceTimersByTime(2000);
      });
      const ENDING = "Your editing session ends in 2 minutes. Saved changes are kept; to go on after that, open the editor again from the experiment's page.";
      count("warnings at two minutes before", screen.queryAllByText(ENDING).length, 1);
      act(() => {
        jest.advanceTimersByTime(60 * 1000);
      });
      const warnings = screen.queryAllByText(ENDING);
      count("warnings", warnings.length, 1);
      expect(warnings[0]).toHaveAttribute("role", "alert");
      expect(document.activeElement).toBe(before);
    } finally {
      jest.useRealTimers();
    }
  });

  it("a session that ends further off than a browser timer can wait gets no warning at once", async () => {
    jest.useFakeTimers({ now: new Date("2026-12-01T10:00:00Z") });
    try {
      const t = env(api(session([HIDE_PROMO], undefined, "2027-01-15T10:00:00Z")));
      await open(t);
      act(() => {
        jest.advanceTimersByTime(60 * 1000);
      });
      count("warnings", screen.queryAllByText(/ends in 2 minutes/).length, 0);
    } finally {
      jest.useRealTimers();
    }
  });

  it("a later read that says the session ended keeps unsaved changes on screen, read-only", async () => {
    const detail = "Your editing session has ended.";
    const t = env((call) => (call.method === "POST" ? { status: 201, body: session() } : { status: 401, body: { detail, reason: "expired" } }));
    await open(t);
    pick(t, HEADING);
    action("Edit text");
    type("Text", "Unsaved words");
    await act(async () => {
      t.self.dispatchEvent(new Event("focus"));
      for (let i = 0; i < 10; i += 1) await Promise.resolve();
    });
    expect(screen.getByRole("alert")).toHaveTextContent(detail);
    expect((screen.getByLabelText("Text") as HTMLInputElement).value).toBe("Unsaved words");
    expect(saveButton()).toBeDisabled();
  });
});

describe("[See it as a visitor]", () => {
  it("stops picking, clears the outline and shows the variant: no link and no window", async () => {
    const t = env(api(session()));
    const opened = jest.spyOn(window, "open").mockImplementation(() => null);
    try {
      await open(t);
      fireEvent.click(screen.getByRole("button", { name: "See it as a visitor" }));
      expect(postedOfType(t.parent, "mode").map((post) => (post.message as { mode: string }).mode)).toEqual(["interact"]);
      expect(postedOfType(t.parent, "highlight").map((post) => (post.message as { selector: unknown }).selector)).toEqual([null]);
      expect(lastPreview(t)).toEqual([HIDE_PROMO]);
      expect(screen.getByRole("button", { name: "Back to editing" })).toHaveAttribute("aria-pressed", "true");
      expect(opened).not.toHaveBeenCalled();
      expect(screen.queryByRole("link", { name: /preview/i })).toBeNull();
    } finally {
      opened.mockRestore();
    }
  });
});

describe("messages", () => {
  const environment = process.env.NODE_ENV;
  afterEach(() => {
    (process.env as Record<string, string | undefined>).NODE_ENV = environment;
  });

  it("preview carries only its changes: another key throws in development and is dropped in production", () => {
    const target = fakeWindow();
    expect(() => sendToPage(target, SITE, "preview", { changes: [], selector: "#x" })).toThrow("preview: unexpected key selector");
    (process.env as Record<string, string | undefined>).NODE_ENV = "production";
    expect(sendToPage(target, SITE, "preview", { changes: [], selector: "#x" })).toBe(false);
    expect(target.posted).toEqual([]);
  });
});

describe("accessibility", () => {
  const audit = async () => {
    const result = await axe.run(screen.getByTestId("visual-editor-panel"), { rules: { "color-contrast": { enabled: false } } });
    expect(result.violations.map((v) => `${v.id}: ${v.nodes.map((n) => n.target).join(", ")}`)).toEqual([]);
  };

  it("has no issue with an action open, a change not found, a refusal and read-only", async () => {
    const t = env(
      api(session([HIDE_PROMO, { op: "set_text", selector: "#gone", text: "x" }]), (_call, n) =>
        n === 0 ? { status: 422, body: { detail: "Refused." } } : { status: 400, body: { detail: "This experiment is no longer a draft." } },
      ),
    );
    await open(t);
    pick(t, IMAGE);
    action("Replace image");
    deliver(t, { cv: 1, type: "applied", report: { path: "/shop", results: [{ index: 0, outcome: "applied" }, { index: 1, outcome: "not_found" }] } });
    await audit();
    type("Image address", "/a.jpg");
    fireEvent.click(screen.getByLabelText("Decorative image (no description)"));
    fireEvent.click(saveButton());
    await settle();
    expect(screen.getByRole("alert")).toHaveTextContent("Refused.");
    await audit();
    fireEvent.click(saveButton());
    await settle();
    expect(screen.getByRole("alert")).toHaveTextContent("This experiment is no longer a draft.");
    expect(saveButton()).toBeDisabled();
    await audit();
  });

  it("has no issue with the two-minute warning showing", async () => {
    jest.useFakeTimers({ now: new Date("2026-12-01T10:00:00Z") });
    let t: TestEnv;
    try {
      t = env(api(session([HIDE_PROMO], undefined, "2026-12-01T10:03:00Z")));
      await open(t);
      act(() => {
        jest.advanceTimersByTime(61 * 1000);
      });
    } finally {
      jest.useRealTimers();
    }
    expect(screen.getByText(/ends in 2 minutes/)).toHaveAttribute("role", "alert");
    await audit();
  });
});
