/**
 * The visual editor panel's design steps under test (#1545): a session whose
 * experiment carries the design the session read returns, an API that
 * answers the exchange, the reads and each save from a script, and helpers
 * to open the panel and go to a step. Saving is checked with a stand-in for
 * the browser's click check (`trustedClick`), which jsdom cannot give; the
 * browser specs click the real Save buttons.
 */
import React from "react";
import { act, fireEvent, render, screen, waitFor, type RenderResult } from "@testing-library/react";
import { PanelApp } from "@/visual-editor/PanelApp";
import { claimMessage, makeEnv, message, sessionBody, SITE, type Answer, type Call, type TestEnv } from "./panel-env";

export const EXPERIMENT_ID = "0d9c2b8e-7f3a-4c5b-9a1e-2f6d8c4b3a10";
export const ETAG_1 = "1".repeat(64);
export const ETAG_2 = "2".repeat(64);
export const ETAG_3 = "3".repeat(64);

export const SEGMENTS = [
  { id: "11111111-1111-4111-8111-111111111111", name: "Returning buyers", kind: "rules", rules_valid: true },
  { id: "22222222-2222-4222-8222-222222222222", name: "Old rules", kind: "rules", rules_valid: false },
  { id: "33333333-3333-4333-8333-333333333333", name: "Beta customers", kind: "id_list", rules_valid: true },
];

/** The session experiment, with its design; `overrides` replace its fields. */
export function designExperiment(overrides: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    id: EXPERIMENT_ID,
    name: "Homepage headline",
    pages: [{ match: "prefix", url: `${SITE}/shop/` }],
    design_etag: ETAG_1,
    variants: [
      { id: "v-control", name: "Control", is_control: true, traffic_allocation: 50, visual_changes: null },
      { id: "v-b", name: "Variant B", is_control: false, traffic_allocation: 50, visual_changes: null },
    ],
    targeting_rules: null,
    metrics: [],
    goals: [],
    mutual_exclusion_group: null,
    holdout: null,
    capabilities: { balance_within: false, country: false },
    ...overrides,
  };
}

export function designSession(overrides: Record<string, unknown> = {}): Record<string, unknown> {
  return sessionBody({ expires_at: "2099-01-01T00:00:00Z", experiment: designExperiment(overrides) });
}

export interface DesignApi {
  /** The session read's answer (GET …/current). */
  read?: () => Answer;
  /** Each design save's answer, by its number from 0. */
  patch?: (call: Call, n: number) => Answer | undefined;
  segments?: () => Answer;
  groups?: () => Answer;
}

/** The API: the exchange opens `opened`; the rest answer from `api`. */
export function designScript(opened: Record<string, unknown>, api: DesignApi = {}) {
  let patches = 0;
  return (call: Call): Answer | undefined => {
    if (call.method === "POST") return { status: 201, body: opened };
    if (call.method === "PATCH") return api.patch ? api.patch(call, patches++) : { status: 200, body: opened };
    if (call.method === "PUT") return { status: 200, body: opened };
    if (call.path.endsWith("/segments")) return api.segments ? api.segments() : { status: 200, body: SEGMENTS };
    if (call.path.endsWith("/exclusion-groups")) return api.groups ? api.groups() : { status: 200, body: [] };
    return api.read ? api.read() : { status: 200, body: opened };
  };
}

/** The browser's check, minus what jsdom cannot give (the browser's trust, and the click's window): a click. */
export const clickCheck = (event: Event) => event.type === "click";

export function designEnv(opened: Record<string, unknown>, api: DesignApi = {}, trusted = clickCheck): TestEnv {
  const t = makeEnv(designScript(opened, api));
  t.env.trustedClick = trusted;
  return t;
}

export async function settle(): Promise<void> {
  await act(async () => {
    for (let i = 0; i < 10; i += 1) await Promise.resolve();
  });
}

export async function openPanel(t: TestEnv): Promise<RenderResult> {
  const rendered = render(<PanelApp env={t.env} />);
  act(() => {
    t.self.dispatchEvent(message(claimMessage(), SITE, t.parent));
  });
  await waitFor(() => expect(screen.getByRole("heading", { name: /^Editing: / })).toBeInTheDocument());
  return rendered;
}

/** Goes to a step by its button in the steps list. */
export function goTo(name: string): void {
  const nav = screen.getByRole("navigation", { name: "Steps" });
  const button = Array.from(nav.querySelectorAll("button")).find((item) => item.textContent?.endsWith(`. ${name}`));
  if (!button) throw new Error(`no step named ${name}`);
  fireEvent.click(button);
}

export const patches = (calls: Call[]) => calls.filter((call) => call.method === "PATCH");
export const writes = (calls: Call[]) => calls.filter((call) => call.method !== "GET" && !call.path.endsWith("/sessions"));
