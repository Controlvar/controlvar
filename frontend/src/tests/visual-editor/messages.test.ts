/**
 * The visual editor's page-panel messages (#1545): the panel's lists equal
 * tests/sdk-contract/visual-messages.json, and sendToPage posts only a listed
 * type with its own keys, to an exact origin, at most 256 KiB.
 */
import fs from "fs";
import path from "path";
import {
  claimFrom,
  MAX_MESSAGE_BYTES,
  MESSAGE_VERSION,
  messageBytes,
  PAGE_TO_PANEL,
  pageMessage,
  PANEL_SENDS,
  PANEL_TO_PAGE,
  sendToPage,
  utf8Bytes,
  type PanelToPageType,
} from "@/visual-editor/messages";
import { fakeWindow } from "./panel-env";

interface Entry {
  type: string;
  keys: string[];
  sent: boolean;
}

const CONTRACT = JSON.parse(
  fs.readFileSync(path.join(__dirname, "..", "..", "..", "..", "tests", "sdk-contract", "visual-messages.json"), "utf8"),
) as { version: number; max_bytes: number; panel_to_page: Entry[]; page_to_panel: Entry[] };

const byType = (entries: Entry[]) => Object.fromEntries(entries.map((entry) => [entry.type, entry.keys]));

describe("the message lists", () => {
  it("equal the contract file, both ways", () => {
    expect(CONTRACT.version).toBe(MESSAGE_VERSION);
    expect(CONTRACT.max_bytes).toBe(MAX_MESSAGE_BYTES);
    expect(byType(CONTRACT.panel_to_page)).toEqual(PANEL_TO_PAGE);
    expect(byType(CONTRACT.page_to_panel)).toEqual(PAGE_TO_PANEL);
  });

  it("mark sent exactly the types this panel sends", () => {
    const sent = CONTRACT.panel_to_page.filter((entry) => entry.sent).map((entry) => entry.type);
    expect(sent.sort()).toEqual([...PANEL_SENDS].sort());
  });

  it("keep the claim message as the page sends it", () => {
    expect(CONTRACT.page_to_panel.find((entry) => entry.type === "claim")).toEqual(
      expect.objectContaining({ keys: ["claim"], sent: true }),
    );
  });
});

describe("sendToPage", () => {
  const environment = process.env.NODE_ENV;
  afterEach(() => {
    (process.env as Record<string, string | undefined>).NODE_ENV = environment;
  });

  it("posts a listed type with its own keys to the exact origin", () => {
    const target = fakeWindow();
    expect(sendToPage(target, "https://shop.example", "highlight", { selector: null })).toBe(true);
    expect(sendToPage(target, "*", "hello")).toBe(true);
    expect(target.posted).toEqual([
      { message: { cv: 1, type: "highlight", selector: null }, targetOrigin: "https://shop.example" },
      { message: { cv: 1, type: "hello" }, targetOrigin: "*" },
    ]);
  });

  const refused: [string, () => [string, PanelToPageType, Record<string, unknown>]][] = [
    ["an unlisted key", () => ["https://shop.example", "ready", { targeting_rules: {} }]],
    ["cv or type in the payload", () => ["https://shop.example", "ready", { type: "preview" }]],
    ["an unknown type", () => ["https://shop.example", "save" as PanelToPageType, {}]],
    ["any origin, for anything but hello", () => ["*", "ready", {}]],
    ["over 256 KiB", () => ["https://shop.example", "preview", { changes: "x".repeat(MAX_MESSAGE_BYTES) }]],
  ];

  it.each(refused)("throws in development on %s", (_name, args) => {
    const target = fakeWindow();
    const [origin, type, payload] = args();
    expect(() => sendToPage(target, origin, type, payload)).toThrow(/^sendToPage: /);
    expect(target.posted).toEqual([]);
  });

  it.each(refused)("drops in production on %s", (_name, args) => {
    (process.env as Record<string, string | undefined>).NODE_ENV = "production";
    const target = fakeWindow();
    const [origin, type, payload] = args();
    expect(sendToPage(target, origin, type, payload)).toBe(false);
    expect(target.posted).toEqual([]);
  });
});

describe("page messages", () => {
  const claim = "Q".repeat(43);

  it("take a claim only in its exact form", () => {
    expect(claimFrom({ cv: 1, type: "claim", claim })).toBe(claim);
    for (const data of [
      { cv: 1, type: "claim", claim, extra: 1 },
      { cv: 1, type: "claim", claim: `${claim}=` },
      { cv: 1, type: "claim", claim: claim.slice(1) },
      { cv: 1, type: "claim", claim: `${claim.slice(1)}+` },
      { cv: "1", type: "claim", claim },
      { type: "claim", claim },
      [1, "claim", claim],
      null,
      `{"cv":1,"type":"claim","claim":"${claim}"}`,
      Object.assign(Object.create({ inherited: true }), { cv: 1, type: "claim", claim }),
    ]) {
      expect(claimFrom(data)).toBeNull();
    }
  });

  it("take a known type with its own keys, and ignore the rest", () => {
    expect(pageMessage({ cv: 1, type: "navigated" })).toEqual({ type: "navigated", data: { cv: 1, type: "navigated" } });
    expect(pageMessage({ cv: 1, type: "claim", claim })).toBeNull();
    expect(pageMessage({ cv: 1, type: "save" })).toBeNull();
    expect(pageMessage({ cv: 1, type: "navigated", url: "https://shop.example/?q=1" })).toBeNull();
    expect(pageMessage({ cv: 2, type: "navigated" })).toBeNull();
    expect(pageMessage({ cv: 1, type: "outline_result", items: "x".repeat(MAX_MESSAGE_BYTES) })).toBeNull();
  });

  it("are measured in UTF-8 bytes", () => {
    for (const text of ["", "abc", "é", "€", "😀", "a\ud800b", "x".repeat(1000)]) {
      expect(utf8Bytes(text)).toBe(Buffer.byteLength(text, "utf8"));
    }
    expect(messageBytes({ a: "é" })).toBe(Buffer.byteLength('{"a":"é"}', "utf8"));
    expect(messageBytes({ toJSON: () => undefined })).toBe(Infinity);
  });
});
