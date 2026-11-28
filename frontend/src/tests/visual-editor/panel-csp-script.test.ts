/**
 * @jest-environment node
 */
import { spawnSync } from "node:child_process";
import { createHash } from "node:crypto";
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";

/**
 * frontend/scripts/panel-csp.mjs (#1545), which the image's builder stage runs
 * after `next build` to write nginx.conf's template with the panel page's
 * script hash. Each case writes a small export of its own to a temporary
 * directory and runs the script with node, as frontend/Dockerfile does; the
 * real exports are the image build's and Browser E2E's.
 */

const FRONTEND = join(__dirname, "..", "..", "..");
const SCRIPT = join(FRONTEND, "scripts", "panel-csp.mjs");
const NGINX = readFileSync(join(FRONTEND, "nginx.conf"), "utf8");
const PLACEHOLDER = "@PANEL_SCRIPT_HASH@";

const CHUNK_LIST = '(self.TURBOPACK=self.TURBOPACK||[]).push(["/_next/static/chunks/a.js"])';
const NEXT_DATA = '<script id="__NEXT_DATA__" type="application/json">{"page":"/visual-editor/panel"}</script>';

let dir = "";

beforeEach(() => {
  dir = mkdtempSync(join(tmpdir(), "panel-csp-"));
});

afterEach(() => {
  rmSync(dir, { recursive: true, force: true });
});

function page(...scripts: string[]): string {
  return `<!DOCTYPE html><html lang="en"><head><script src="/_next/static/chunks/b.js" async=""></script></head><body><div id="__next"></div>${scripts.join("")}</body></html>`;
}

function source(body: string): string {
  return `'sha256-${createHash("sha256").update(body, "utf8").digest("base64")}'`;
}

function run(html: string | null, conf: string = NGINX, extra: string[] = []) {
  const exportDir = join(dir, "out");
  mkdirSync(join(exportDir, "visual-editor"), { recursive: true });
  if (html !== null) writeFileSync(join(exportDir, "visual-editor", "panel.html"), html);
  const nginx = join(dir, "nginx.conf");
  writeFileSync(nginx, conf);
  const out = join(dir, "nginx", "default.conf.template");
  const args = extra.length ? extra : ["--export-dir", exportDir, "--nginx", nginx, "--out", out];
  const result = spawnSync(process.execPath, [SCRIPT, ...args], { encoding: "utf8" });
  return { status: result.status, stderr: result.stderr, stdout: result.stdout, out };
}

function changedLines(before: string, after: string): number[] {
  const a = before.split("\n");
  const b = after.split("\n");
  expect(b).toHaveLength(a.length);
  return b.flatMap((line, i) => (line !== a[i] ? [i] : []));
}

describe("panel-csp.mjs writes the template with the panel's script hash", () => {
  it("replaces the placeholder with the hash of the page's one inline script, and changes nothing else", () => {
    const result = run(page(`<script>${CHUNK_LIST}</script>`, NEXT_DATA));
    expect({ status: result.status, stderr: result.stderr }).toEqual({ status: 0, stderr: "" });
    const written = readFileSync(result.out, "utf8");
    const changed = changedLines(NGINX, written);
    expect(changed).toHaveLength(1);
    const [index] = changed;
    const before = NGINX.split("\n")[index];
    expect(before).toContain(`script-src 'self' ${PLACEHOLDER};`);
    expect(written.split("\n")[index]).toBe(before.replace(PLACEHOLDER, source(CHUNK_LIST)));
    expect(written).not.toContain(PLACEHOLDER);
    expect(written.match(/'sha256-/g)).toHaveLength(1);
  });

  it("does not count scripts with a src, JSON, ld+json, importmap or speculationrules", () => {
    const result = run(
      page(
        `<script>${CHUNK_LIST}</script>`,
        NEXT_DATA,
        '<script type="application/ld+json">{"@type":"WebPage"}</script>',
        '<script type="importmap">{"imports":{}}</script>',
        '<script type="speculationrules">{"prefetch":[]}</script>',
        '<script src="/_next/static/chunks/c.js"></script>',
      ),
    );
    expect({ status: result.status, stderr: result.stderr }).toEqual({ status: 0, stderr: "" });
    expect(readFileSync(result.out, "utf8")).toContain(`script-src 'self' ${source(CHUNK_LIST)};`);
  });

  it.each([
    ["two inline scripts", page(`<script>${CHUNK_LIST}</script>`, "<script>window.x=1</script>", NEXT_DATA), "2 != 1"],
    ["a module script beside it", page(`<script>${CHUNK_LIST}</script>`, '<script type="module">1</script>'), "2 != 1"],
    ["a text/javascript script beside it", page(`<script>${CHUNK_LIST}</script>`, '<SCRIPT TYPE="text/javascript">1</SCRIPT>'), "2 != 1"],
    ["no inline script", page(NEXT_DATA), "0 != 1"],
  ])("refuses a page with %s", (_name, html, message) => {
    const result = run(html);
    expect(result.status).toBe(1);
    expect(result.stderr).toContain(message);
    expect(existsSync(result.out)).toBe(false);
  });

  it("refuses an export with no panel page", () => {
    const result = run(null);
    expect(result.status).toBe(1);
    expect(result.stderr).toContain("panel.html not found");
    expect(existsSync(result.out)).toBe(false);
  });

  it.each([
    ["no placeholder", NGINX.replace(PLACEHOLDER, ""), "0 times, not once"],
    ["two placeholders", NGINX.replace("server_tokens off;", `server_tokens off; # ${PLACEHOLDER}`), "2 times, not once"],
    [
      "the placeholder outside the panel location",
      NGINX.replace(PLACEHOLDER, "").replace("server_tokens off;", `server_tokens off; # ${PLACEHOLDER}`),
      "outside `location = /visual-editor/panel`",
    ],
    ["no panel location", NGINX.replace("location = /visual-editor/panel {", "location = /visual-editor/other {"), "0 `location = /visual-editor/panel` blocks"],
  ])("refuses nginx.conf with %s", (_name, conf, message) => {
    const result = run(page(`<script>${CHUNK_LIST}</script>`), conf);
    expect(result.status).toBe(1);
    expect(result.stderr).toContain(message);
    expect(existsSync(result.out)).toBe(false);
  });

  it("refuses to run without --out", () => {
    const result = run(page(`<script>${CHUNK_LIST}</script>`), NGINX, ["--export-dir", join(dir, "out"), "--nginx", join(dir, "nginx.conf")]);
    expect(result.status).toBe(1);
    expect(result.stderr).toContain("--out <path> is required");
  });
});
