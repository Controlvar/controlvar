/**
 * A stand-in for the panel page's surroundings (#1545): its own window (an
 * EventTarget that receives the messages), its document, a parent and a top
 * that record what the panel posts, and a fetch that answers from a script.
 */
import type { PanelEnv } from "@/visual-editor/controller";

export const SITE = "https://shop.example";
export const OTHER_SITE = "https://other.example";
export const CLAIM = "A".repeat(21) + "_" + "b".repeat(20) + "-";
export const TOKEN = `tok_${"t".repeat(44)}`;

export interface Posted {
  message: unknown;
  targetOrigin: string;
}

export interface FakeWindow {
  posted: Posted[];
  postMessage(message: unknown, targetOrigin: string): void;
}

export function fakeWindow(): FakeWindow {
  const posted: Posted[] = [];
  return { posted, postMessage: (message, targetOrigin) => posted.push({ message, targetOrigin }) };
}

export interface Call {
  path: string;
  method: string;
  headers: Record<string, string>;
  body: unknown;
}

export interface Answer {
  status: number;
  body?: unknown;
}

/** Answers each call in turn; a missing answer leaves the call pending. */
export type Script = (call: Call, index: number) => Answer | Promise<Answer> | undefined;

export interface TestEnv {
  env: PanelEnv;
  self: EventTarget;
  doc: EventTarget & { visibilityState: string };
  parent: FakeWindow;
  calls: Call[];
}

export function sessionBody(overrides: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    token: TOKEN,
    expires_at: "2026-11-27T22:00:00Z",
    site_origins: [SITE],
    experiment: { id: "0d9c2b8e-7f3a-4c5b-9a1e-2f6d8c4b3a10", name: "Homepage headline" },
    ...overrides,
  };
}

export function makeEnv(script: Script, options: { nested?: boolean; unframed?: boolean } = {}): TestEnv {
  const self = new EventTarget();
  const doc = Object.assign(new EventTarget(), { visibilityState: "visible" });
  const parent = fakeWindow();
  const calls: Call[] = [];
  const fetch = (input: string, init: RequestInit): Promise<Response> => {
    const call: Call = {
      path: input,
      method: String(init.method ?? "GET"),
      headers: { ...(init.headers as Record<string, string>) },
      body: typeof init.body === "string" ? JSON.parse(init.body) : null,
    };
    calls.push(call);
    const answer = script(call, calls.length - 1);
    if (answer === undefined) return new Promise<Response>(() => undefined);
    return Promise.resolve(answer).then(
      (given) => ({ status: given.status, json: async () => given.body ?? null }) as unknown as Response,
    );
  };
  const top = options.nested ? fakeWindow() : parent;
  const env: PanelEnv = {
    self,
    doc,
    parent: options.unframed ? (self as unknown as FakeWindow) : parent,
    top: options.unframed ? self : top,
    fetch,
  };
  return { env, self, doc, parent, calls };
}

/** A message event as the browser delivers one: data, origin and source. */
export function message(data: unknown, origin: string, source: unknown): MessageEvent {
  const event = new MessageEvent("message", { data, origin });
  Object.defineProperty(event, "source", { value: source });
  return event;
}

export function claimMessage(claim = CLAIM): Record<string, unknown> {
  return { cv: 1, type: "claim", claim };
}

/** Fails naming the count, as `<name> <actual> != <expected>`. */
export function count(name: string, actual: number, expected: number): void {
  if (actual !== expected) throw new Error(`${name} ${actual} != ${expected}`);
}

export function exchanges(calls: Call[]): Call[] {
  return calls.filter((call) => call.method === "POST" && call.path === "/api/v1/visual-editor/sessions");
}

export function reads(calls: Call[]): Call[] {
  return calls.filter((call) => call.method === "GET" && call.path === "/api/v1/visual-editor/sessions/current");
}

export function postedOfType(parent: FakeWindow, type: string): Posted[] {
  return parent.posted.filter((post) => (post.message as { type?: unknown }).type === type);
}
