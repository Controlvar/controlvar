/**
 * The visual editor panel's sign-in (#1545): hello, the one exchange of the
 * page's claim, `ready` after the 201, the API's refusals shown as they come,
 * a second read after a server error, and page messages that only fill the
 * panel. The panel's surroundings and the API are stand-ins (./panel-env.ts).
 */
import React from "react";
import { act, render, screen, waitFor } from "@testing-library/react";
import { PanelApp } from "@/visual-editor/PanelApp";
import { startPanel } from "@/visual-editor/controller";
import {
  CLAIM,
  claimMessage,
  count,
  exchanges,
  makeEnv,
  message,
  OTHER_SITE,
  postedOfType,
  reads,
  sessionBody,
  SITE,
  TOKEN,
  type Answer,
  type TestEnv,
} from "./panel-env";

const CLOSED_HEADING = "The visual editor closed";

const opened: Answer = { status: 201, body: sessionBody() };

function deliver(t: TestEnv, data: unknown, origin = SITE, source: unknown = t.parent): void {
  act(() => {
    t.self.dispatchEvent(message(data, origin, source));
  });
}

async function settle(): Promise<void> {
  await act(async () => {
    for (let i = 0; i < 5; i += 1) await Promise.resolve();
  });
}

/** Render the panel, hand it the claim and wait for the session to start. */
async function openPanel(t: TestEnv): Promise<void> {
  render(<PanelApp env={t.env} />);
  deliver(t, claimMessage());
  await waitFor(() => expect(screen.getByRole("heading", { name: /^Editing: / })).toBeInTheDocument());
}

/** The panel's tab comes back into view. */
async function backInView(t: TestEnv): Promise<void> {
  act(() => {
    t.doc.dispatchEvent(new Event("visibilitychange"));
  });
  await settle();
}

describe("the exchange", () => {
  it("says hello once, then exchanges one claim from its parent, once, under React's double effect", async () => {
    const t = makeEnv(() => opened);
    render(
      <React.StrictMode>
        <PanelApp env={t.env} />
      </React.StrictMode>,
    );
    deliver(t, claimMessage());
    deliver(t, claimMessage());
    await settle();
    count("exchanges", exchanges(t.calls).length, 1);
    const [call] = exchanges(t.calls);
    expect(Object.keys(call.body as object).sort()).toEqual(["claim", "page_origin"]);
    expect(call.body).toEqual({ claim: CLAIM, page_origin: SITE });
    expect(call.headers).toEqual({ "Content-Type": "application/json" });
    deliver(t, claimMessage());
    await settle();
    count("exchanges after a later claim", exchanges(t.calls).length, 1);
    count("hellos", postedOfType(t.parent, "hello").length, 1);
    expect(postedOfType(t.parent, "hello")).toEqual([{ message: { cv: 1, type: "hello" }, targetOrigin: "*" }]);
  });

  it.each([SITE, OTHER_SITE])("sends the origin of the message that handed the claim over (%s)", async (origin) => {
    const t = makeEnv(() => opened);
    render(<PanelApp env={t.env} />);
    deliver(t, claimMessage(), origin);
    await settle();
    expect((exchanges(t.calls)[0]?.body as { page_origin?: unknown })?.page_origin).toBe(origin);
  });

  const notClaims: [string, (t: TestEnv) => void][] = [
    ["from another window", (t) => deliver(t, claimMessage(), SITE, {})],
    ["from the panel itself", (t) => deliver(t, claimMessage(), SITE, t.self)],
    ["with an extra key", (t) => deliver(t, { ...claimMessage(), page_origin: SITE })],
    ["42 characters", (t) => deliver(t, claimMessage(CLAIM.slice(0, 42)))],
    ["44 characters", (t) => deliver(t, claimMessage(`${CLAIM}A`))],
    ["with padding", (t) => deliver(t, claimMessage(`${CLAIM.slice(0, 42)}=`))],
    ["cv 2", (t) => deliver(t, { ...claimMessage(), cv: 2 })],
    ["a string", (t) => deliver(t, JSON.stringify(claimMessage()))],
  ];
  it.each(notClaims)("exchanges nothing for a claim %s", async (_name, send) => {
    const t = makeEnv(() => opened);
    render(<PanelApp env={t.env} />);
    send(t);
    await settle();
    count("exchanges", exchanges(t.calls).length, 0);
  });
});

describe("ready", () => {
  it("is posted only after the 201, once, to the origin that handed the claim over", async () => {
    let answer: (given: Answer) => void = () => undefined;
    const t = makeEnv(() => new Promise<Answer>((resolve) => (answer = resolve)));
    render(<PanelApp env={t.env} />);
    deliver(t, claimMessage());
    await settle();
    count("ready before 201", postedOfType(t.parent, "ready").length, 0);
    expect(screen.getByRole("status")).toHaveTextContent("Opening the editor…");
    answer(opened);
    await settle();
    expect(postedOfType(t.parent, "ready")).toEqual([{ message: { cv: 1, type: "ready" }, targetOrigin: SITE }]);
  });

  it.each([401, 403, 409, 422])("is not posted after a %s, and the API's detail is shown", async (status) => {
    const detail = `The API's text for ${status}.`;
    const t = makeEnv(() => ({ status, body: { detail } }));
    render(<PanelApp env={t.env} />);
    deliver(t, claimMessage());
    await settle();
    count(`ready after ${status}`, postedOfType(t.parent, "ready").length, 0);
    expect(screen.getByRole("status")).toHaveTextContent(detail);
    expect(document.activeElement).toBe(screen.getByRole("heading", { name: CLOSED_HEADING }));
  });

  it("is not posted after a server error or a network failure", async () => {
    for (const fail of [() => ({ status: 503 }), () => Promise.reject(new TypeError("Failed to fetch"))]) {
      const t = makeEnv(fail as () => Answer);
      const view = render(<PanelApp env={t.env} />);
      deliver(t, claimMessage());
      await settle();
      count("ready after a failure", postedOfType(t.parent, "ready").length, 0);
      expect(screen.getByRole("status")).toHaveTextContent(
        "The visual editor could not reach Controlvar. Open the editor again from the experiment's page in Controlvar.",
      );
      view.unmount();
    }
  });
});

describe("why the editor closed", () => {
  const reasons = ["reopened", "ticket_reused", "started", "signed_out", "scheduled", "expired", "not_recognised"];

  it.each(reasons)("a 401 with reason %s shows that answer's detail, with focus on the heading", async (reason) => {
    const detail = `The server's text for ${reason}.`;
    const t = makeEnv((call) => (call.method === "POST" ? opened : { status: 401, body: { detail, reason } }));
    await openPanel(t);
    await backInView(t);
    expect(screen.getByRole("status")).toHaveTextContent(detail);
    expect(screen.getByRole("status").textContent).toBe(detail);
    expect(document.activeElement).toBe(screen.getByRole("heading", { name: CLOSED_HEADING }));
    expect(reads(t.calls).map((call) => call.headers)).toEqual([{ Authorization: `Bearer ${TOKEN}` }]);
  });
});

describe("a later read of the session", () => {
  it("after a server error, reads once more and shows what that answer says", async () => {
    const detail = "The server's text for not_recognised.";
    const answers: Answer[] = [{ status: 503 }, { status: 401, body: { detail, reason: "not_recognised" } }];
    const t = makeEnv((call) => (call.method === "POST" ? opened : answers.shift()));
    await openPanel(t);
    await backInView(t);
    count("reads", reads(t.calls).length, 2);
    expect(screen.getByRole("status")).toHaveTextContent(detail);
  });

  it("after a 401, reads only once", async () => {
    const t = makeEnv((call) =>
      call.method === "POST" ? opened : { status: 401, body: { detail: "Closed.", reason: "expired" } },
    );
    await openPanel(t);
    await backInView(t);
    count("401: reads", reads(t.calls).length, 1);
  });

  it("after two server errors, stays open and says Controlvar did not answer", async () => {
    const t = makeEnv((call) => (call.method === "POST" ? opened : { status: 502 }));
    await openPanel(t);
    await backInView(t);
    count("reads", reads(t.calls).length, 2);
    expect(screen.getByRole("heading", { name: "Editing: Homepage headline" })).toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent("Controlvar did not answer.");
  });

  it("happens when the panel takes focus or its tab comes into view, never on its own", async () => {
    const t = makeEnv((call) => (call.method === "POST" ? opened : { status: 200, body: sessionBody() }));
    await openPanel(t);
    await settle();
    count("reads before", reads(t.calls).length, 0);
    act(() => {
      t.self.dispatchEvent(new Event("focus"));
    });
    await settle();
    count("reads after focus", reads(t.calls).length, 1);
    t.doc.visibilityState = "hidden";
    await backInView(t);
    count("reads while hidden", reads(t.calls).length, 1);
    t.doc.visibilityState = "visible";
    await backInView(t);
    count("reads back in view", reads(t.calls).length, 2);
  });
});

describe("page messages", () => {
  const full: [string, Record<string, unknown>][] = [
    [
      "picked",
      {
        selector: "#add-to-cart",
        matches: 1,
        tag: "button",
        text: "Add to cart",
        text_only: true,
        attributes: { "aria-label": "Add to cart" },
        styles: { color: "rgb(0, 0, 0)" },
        in_picture: false,
      },
    ],
    ["navigated", {}],
    ["applied", { report: [{ op: "set_text", applied: true }] }],
    ["outline_result", { items: [{ selector: "#add-to-cart", tag: "button", text: "Add to cart" }] }],
    ["save", { variant_id: "v1", changes: [] }],
    ["start", {}],
  ];

  it("with full payloads, and the unknown save and start, make no request", async () => {
    const t = makeEnv((call) => (call.method === "POST" ? opened : { status: 200, body: sessionBody() }));
    await openPanel(t);
    const before = t.calls.length;
    for (const [type, payload] of full) deliver(t, { cv: 1, type, ...payload });
    await settle();
    count("fetches", t.calls.length - before, 0);
  });

  it("are taken only from the parent, on one of the session's sites", async () => {
    const t = makeEnv(() => opened);
    await openPanel(t);
    const picked = { cv: 1, type: "picked", ...full[0][1] };
    const pickedOf = () => {
      const state = startPanel(t.env).state();
      return state.phase === "open" ? state.picked : "not open";
    };
    deliver(t, picked, OTHER_SITE);
    deliver(t, picked, SITE, {});
    expect(pickedOf()).toBeNull();
    deliver(t, { ...picked, extra: 1 });
    expect(pickedOf()).toBeNull();
    deliver(t, picked);
    expect(pickedOf()).toEqual(picked);
  });
});

describe("where the panel opens", () => {
  it("inside another page's frame: the closed text, no hello and no exchange", async () => {
    const t = makeEnv(() => opened, { nested: true });
    render(<PanelApp env={t.env} />);
    deliver(t, claimMessage());
    await settle();
    count("nested: exchange calls", exchanges(t.calls).length, 0);
    expect(t.parent.posted).toEqual([]);
    expect(screen.getByRole("status").textContent).toBe(
      "The visual editor opens only directly in your page, not inside another page's frame. Open the editor again from the experiment's page in Controlvar.",
    );
    expect(document.activeElement).toBe(screen.getByRole("heading", { name: "The visual editor did not open" }));
  });

  it("on its own, not in a page: no hello, and it waits", async () => {
    const t = makeEnv(() => opened, { unframed: true });
    render(<PanelApp env={t.env} />);
    await settle();
    expect(t.parent.posted).toEqual([]);
    expect(screen.getByText("Waiting for your page.")).toBeInTheDocument();
  });

  it("links to the experiment's page in a new tab", async () => {
    const t = makeEnv(() => opened);
    await openPanel(t);
    const link = screen.getByRole("link", { name: "Open the experiment's page in Controlvar" });
    expect(link).toHaveAttribute("href", "/experiments/0d9c2b8e-7f3a-4c5b-9a1e-2f6d8c4b3a10");
    expect(link).toHaveAttribute("target", "_blank");
    expect(link).toHaveAttribute("rel", "noopener noreferrer");
  });
});
