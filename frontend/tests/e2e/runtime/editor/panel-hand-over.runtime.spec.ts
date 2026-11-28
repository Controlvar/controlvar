import type { Page } from "@playwright/test";
import { claimSettled, FRAME_SELECTOR, html, newTicket } from "../editor";
import { expect, test } from "../runtime.fixture";
import {
  abortOthers,
  EDITOR,
  panelFrame,
  panelOpened,
  routeEditor,
  routeSites,
  SECOND,
  SITE,
  siteSnippet,
} from "./panel";

/**
 * The editor link's values reach only the real panel, once (#1545). The
 * page's own script, right after the snippet, wraps browser functions and
 * records whatever passes through them. Up to the moment the panel's `ready`
 * reaches the page (recorded by a listener added at document start), the only
 * record is one `then` lookup on a Response; over the whole run, no record
 * holds the link's value or the claim.
 */

// Playwright's trace recorder calls into the page's own world (bind, call,
// addEventListener) while a test runs; it would show up in the records.
test.use({ trace: "off" });

const WRAP = `(function () {
  var log = window.__log;
  var flags = (window.__flags = []);
  var RA = Reflect.apply;
  var slice = Array.prototype.slice;
  var stringify = JSON.stringify;
  var protoOf = Object.getPrototypeOf;
  var plain = Object.prototype;
  var toString = Object.prototype.toString;
  var getDesc = Object.getOwnPropertyDescriptor;
  var define = Object.defineProperty;
  var CLAIM = "/visual-editor/tickets/claim";
  function describe(value) {
    try {
      if (typeof value === "string") return value;
      return stringify(value, function (key, v) {
        if (typeof v === "function") return "[function]";
        if (v && typeof v === "object" && !Array.isArray(v) && protoOf(v) !== plain && protoOf(v) !== null) return "[object]";
        return v;
      });
    } catch (e) {
      return "[unserialisable]";
    }
  }
  function record(where, values) {
    for (var i = 0; i < values.length; i++) log[log.length] = where + " " + describe(values[i]);
  }
  function isClaimResponse(value) {
    try {
      return value instanceof Response && String(value.url).indexOf(CLAIM) >= 0;
    } catch (e) {
      return false;
    }
  }

  var frameWindow = getDesc(HTMLIFrameElement.prototype, "contentWindow");
  define(HTMLIFrameElement.prototype, "contentWindow", {
    configurable: true,
    get: function () {
      var real = RA(frameWindow.get, this, []);
      if (real === null) return null;
      return {
        postMessage: function (message, target) {
          record("contentWindow.postMessage", [message, target]);
          return real.postMessage(message, target);
        },
      };
    },
  });

  var post = Window.prototype.postMessage;
  Window.prototype.postMessage = function (message, target) {
    record("Window.prototype.postMessage", [message, target]);
    return RA(post, this, [message, target]);
  };

  var listen = EventTarget.prototype.addEventListener;
  EventTarget.prototype.addEventListener = function (type, listener, options) {
    record("addEventListener", [type]);
    var wrapped = listener;
    if (typeof listener === "function") {
      wrapped = function (event) {
        if (event && event.type === "message") record("listener", [event.data]);
        return RA(listener, this, [event]);
      };
    }
    return RA(listen, this, [type, wrapped, options]);
  };

  var bind = Function.prototype.bind;
  Function.prototype.call = function () {
    record("Function.prototype.call", RA(slice, arguments, []));
    return RA(this, arguments[0], RA(slice, arguments, [1]));
  };
  Function.prototype.apply = function (thisArg, args) {
    record("Function.prototype.apply", [thisArg, args]);
    return RA(this, thisArg, args || []);
  };
  Function.prototype.bind = function () {
    record("Function.prototype.bind", RA(slice, arguments, []));
    return RA(bind, this, RA(slice, arguments, []));
  };
  Reflect.apply = function (target, thisArg, args) {
    record("Reflect.apply", [thisArg, args]);
    return RA(target, thisArg, args);
  };

  ["data", "origin", "source"].forEach(function (name) {
    var descriptor = getDesc(MessageEvent.prototype, name);
    define(MessageEvent.prototype, name, {
      configurable: true,
      get: function () {
        var value = RA(descriptor.get, this, []);
        record("MessageEvent." + name, [value]);
        return value;
      },
    });
  });

  var fetchBefore = window.fetch;
  window.fetch = function (input, init) {
    record("fetch", [String(input), init]);
    return RA(fetchBefore, window, [input, init]);
  };
  ["json", "text"].forEach(function (name) {
    var method = Response.prototype[name];
    Response.prototype[name] = function () {
      record("Response." + name, [this.url]);
      if (isClaimResponse(this)) flags[flags.length] = "Response.prototype." + name + " called on the claim's response";
      return RA(method, this, []);
    };
  });
  var parse = JSON.parse;
  JSON.parse = function (text, reviver) {
    record("JSON.parse", [text]);
    return RA(parse, JSON, [text, reviver]);
  };
  var then = Promise.prototype.then;
  Promise.prototype.then = function (onFulfilled, onRejected) {
    var wrapped = onFulfilled;
    if (typeof onFulfilled === "function") {
      wrapped = function (value) {
        record("Promise.prototype.then", [value]);
        if (isClaimResponse(value)) flags[flags.length] = "Promise.prototype.then saw the claim's response";
        return RA(onFulfilled, undefined, [value]);
      };
    }
    return RA(then, this, [wrapped, onRejected]);
  };

  function thenLookup() {
    log[log.length] = "then " + RA(toString, this, []);
    return undefined;
  }
  define(Object.prototype, "then", { configurable: true, get: thenLookup });
  define(Response.prototype, "then", { configurable: true, get: thenLookup });
})();`;

/**
 * At document start, in the site's top window: the log the page's script
 * fills, and a listener, added before any other, that records how long the
 * log was when the panel's `ready` arrived, then marks the page for the test
 * (which waits for the mark from outside the page's own scripts).
 */
function atDocumentStart([site, editor]: readonly [string, string]): void {
  if (window.top !== window || location.origin !== site) return;
  const RA = Reflect.apply;
  const dataOf = (Object.getOwnPropertyDescriptor(MessageEvent.prototype, "data") as PropertyDescriptor).get as () => unknown;
  const originOf = (Object.getOwnPropertyDescriptor(MessageEvent.prototype, "origin") as PropertyDescriptor).get as () => string;
  const own = window as unknown as { __log: string[]; __readyAt: number };
  own.__log = [];
  own.__readyAt = -1;
  window.addEventListener("message", (event) => {
    if (own.__readyAt >= 0 || RA(originOf, event, []) !== editor) return;
    const data = RA(dataOf, event, []) as { type?: unknown } | null;
    if (data !== null && typeof data === "object" && Object.getOwnPropertyDescriptor(data, "type")?.value === "ready") {
      own.__readyAt = own.__log.length;
      document.documentElement.setAttribute("data-ready-seen", "1");
    }
  });
}

const PAGE = html(`${siteSnippet(SITE)}<script>${WRAP}</script>`, "<p>page</p>");

interface Records {
  log: string[];
  readyAt: number;
  flags: string[];
}

async function records(page: Page): Promise<Records> {
  return page.evaluate(() => {
    const own = window as unknown as { __log: string[]; __readyAt: number; __flags: string[] };
    return { log: own.__log.slice(), readyAt: own.__readyAt, flags: own.__flags.slice() };
  });
}

/** Every place on the page a value could be left: markup, the frame's src, both storages, cookies. */
async function leftOnPage(page: Page): Promise<string> {
  return page.evaluate((selector) => {
    const parts = [document.documentElement.outerHTML, document.querySelector(selector)?.getAttribute("src") ?? ""];
    for (const storage of [localStorage, sessionStorage]) {
      for (let i = 0; i < storage.length; i += 1) {
        const key = storage.key(i) ?? "";
        parts.push(key, storage.getItem(key) ?? "");
      }
    }
    parts.push(document.cookie);
    return parts.join("\n");
  }, FRAME_SELECTOR);
}

function expectNothingHolds(found: Records, left: string, values: Record<string, string>): void {
  expect(found.flags, "calls on the claim's response").toEqual([]);
  for (const [name, value] of Object.entries(values)) {
    expect(found.log.filter((entry) => entry.includes(value)), `patches that saw the ${name}`).toEqual([]);
    expect(left.includes(value), `the page holds the ${name}`).toBe(false);
  }
}

test("up to the panel's ready the page's patches record one then lookup on a Response, and none ever sees the link or the claim", async ({
  page,
  context,
  visualPackage,
}) => {
  await abortOthers(context);
  let release: () => void = () => undefined;
  const held = new Promise<void>((resolve) => (release = resolve));
  await context.addInitScript(atDocumentStart, [SITE, EDITOR] as const);
  const editor = await routeEditor(context);
  const sites = await routeSites(context, visualPackage, { [SITE]: { "/a/b": PAGE } }, { holdClaim: held });
  const ticket = newTicket();
  await page.goto(`${SITE}/a/b#controlvar-editor=${ticket}`, { waitUntil: "load" });

  // The claim request is answered only once the panel has hydrated and said hello.
  const frame = await panelFrame(page);
  await expect(frame.getByTestId("visual-editor-panel-ready")).toBeVisible();
  release();
  await page.waitForSelector("html[data-ready-seen]", { state: "attached" });
  await panelOpened(frame);

  const found = await records(page);
  expect(found.flags, "calls on the claim's response").toEqual([]);
  expect(found.readyAt, "the panel's ready reached the page").toBeGreaterThanOrEqual(0);
  const upToReady = found.log.slice(0, found.readyAt);
  const lookups = upToReady.filter((entry) => entry.startsWith("then "));
  expect(lookups.length, `then lookups ${lookups.length} != 1`).toBe(1);
  expect(lookups[0]).toBe("then [object Response]");
  expect(upToReady.filter((entry) => !entry.startsWith("then ")), "other records up to ready").toEqual([]);

  const claim = (sites.claims()[0].body as { claim: string }).claim;
  expect(editor.exchanges().map((call) => (call.body as { claim?: string }).claim), "claims the panel got").toEqual([claim]);
  expectNothingHolds(found, await leftOnPage(page), { "editor link": ticket, claim });
});

const RECORDER = html(
  `<script>
window.__received = [];
addEventListener("message", function (e) { window.__received.push({ origin: e.origin, data: e.data }); });
parent.postMessage({ cv: 1, type: "hello" }, "*");
</script>`,
  "<p>second</p>",
);

test("when the panel frame moves to another origin after hello, that origin gets no claim", async ({
  page,
  context,
  visualPackage,
}) => {
  await abortOthers(context);
  let release: () => void = () => undefined;
  const held = new Promise<void>((resolve) => (release = resolve));
  await context.addInitScript(atDocumentStart, [SITE, EDITOR] as const);
  await routeEditor(context);
  const sites = await routeSites(context, visualPackage, { [SITE]: { "/a/b": PAGE }, [SECOND]: { "/second": RECORDER } }, { holdClaim: held });
  const ticket = newTicket();
  await page.goto(`${SITE}/a/b#controlvar-editor=${ticket}`, { waitUntil: "load" });
  const frame = await panelFrame(page);
  await expect(frame.getByTestId("visual-editor-panel-ready")).toBeVisible();
  await frame.evaluate((url) => {
    location.href = url;
  }, `${SECOND}/second`);
  await expect.poll(() => page.frames().some((candidate) => candidate.url() === `${SECOND}/second`)).toBe(true);
  const second = page.frames().find((candidate) => candidate.url() === `${SECOND}/second`);
  await second?.waitForLoadState("load");

  release();
  await claimSettled(page);
  await page.evaluate(() => new Promise((resolve) => setTimeout(resolve, 50)));
  const received = (await second?.evaluate(
    () => (window as unknown as { __received: { origin: string; data: { type?: string } | null }[] }).__received,
  )) ?? [];
  expect(
    received.filter((message) => message.data?.type === "claim").map((message) => message.origin),
    `${new URL(SECOND).host} got the claim`,
  ).toEqual([]);
  const claim = (sites.claims()[0].body as { claim: string }).claim;
  expectNothingHolds(await records(page), await leftOnPage(page), { "editor link": ticket, claim });
});
