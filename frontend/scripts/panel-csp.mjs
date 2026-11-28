#!/usr/bin/env node
/**
 * Write the dashboard's nginx template with the visual editor panel's script hash.
 *
 * nginx.conf serves the panel page (src/pages/visual-editor/panel.tsx,
 * exported as `out/visual-editor/panel.html`) from `location =
 * /visual-editor/panel`, under a Content-Security-Policy of its own whose
 * script-src is 'self' plus one hash: the static export puts one executable
 * inline script in every page (the bundler's list of the page's chunks), and
 * its text changes whenever the page's chunks do. So the hash is taken here,
 * from the export the image serves, and written in place of the one
 * PANEL_SCRIPT_HASH placeholder (`@PANEL_SCRIPT_HASH@`) in nginx.conf. Nothing
 * in the repository holds a hash value.
 *
 * Run in the image's builder stage, after `next build`, once per profile
 * build (frontend/Dockerfile); the runtime stage copies the written template
 * to /etc/nginx/templates/, where docker-entrypoint.sh fills
 * `${API_UPSTREAM}` and `${CSP_CONNECT_SRC}` at start-up as before:
 *
 *   node scripts/panel-csp.mjs --out /app/nginx/default.conf.template
 *   node scripts/panel-csp.mjs --export-dir out --nginx nginx.conf --out path
 *
 * It writes nothing and exits 1 unless:
 *   - the panel page exists and holds exactly 1 executable inline script: a
 *     <script> with no src whose type is empty or a JavaScript type
 *     (`application/json`, such as `__NEXT_DATA__`, `application/ld+json`,
 *     `importmap`, `speculationrules` and any other type are not counted);
 *   - nginx.conf holds the placeholder exactly once, on a line inside
 *     `location = /visual-editor/panel`;
 *   - the template it would write equals nginx.conf with only that line
 *     changed, and that line now carries the hash.
 *
 * The hash is the CSP source a browser computes: base64(sha256(the exact text
 * between the tags)), written `'sha256-…'`.
 */

import { createHash } from 'node:crypto';
import { existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const here = dirname(fileURLToPath(import.meta.url));
const frontendDir = resolve(here, '..');

const PLACEHOLDER = '@PANEL_SCRIPT_HASH@';
const PANEL_PAGE = join('visual-editor', 'panel.html');
const PANEL_LOCATION = /^\s*location\s*=\s*\/visual-editor\/panel\s*\{\s*$/;
const BLOCK_END = /^\s*\}\s*$/;

/** The script types a browser runs; any other type is data. */
const JS_TYPES = new Set([
  '',
  'text/javascript',
  'application/javascript',
  'module',
  'text/ecmascript',
  'application/ecmascript',
  'text/jscript',
  'text/livescript',
  'application/x-javascript',
  'application/x-ecmascript',
  'text/x-javascript',
  'text/x-ecmascript',
  'text/javascript1.0',
  'text/javascript1.5',
]);

class Refused extends Error {}

function refuse(message) {
  throw new Refused(message);
}

/** The attributes of a `<script …>` open tag, by lower-cased name. */
function attributes(openTag) {
  const attrs = new Map();
  const body = openTag.slice('<script'.length, -1);
  const re = /([^\s"'=<>/]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'=<>`]+)))?/g;
  for (const m of body.matchAll(re)) {
    const name = m[1].toLowerCase();
    if (!attrs.has(name)) attrs.set(name, m[2] ?? m[3] ?? m[4] ?? '');
  }
  return attrs;
}

/** Every `<script>` of an HTML page: its open tag and the exact text between the tags. */
function scripts(html) {
  const out = [];
  const low = html.toLowerCase();
  let i = 0;
  for (;;) {
    const start = low.indexOf('<script', i);
    if (start < 0) break;
    const gt = low.indexOf('>', start);
    if (gt < 0) refuse(`an unterminated <script tag at offset ${start}`);
    const end = low.indexOf('</script', gt);
    if (end < 0) refuse(`a <script> with no </script> at offset ${start}`);
    out.push({ openTag: html.slice(start, gt + 1), body: html.slice(gt + 1, end) });
    i = end + 1;
  }
  return out;
}

/** The page's executable inline scripts, each with its CSP source. */
function inlineScripts(html) {
  return scripts(html)
    .filter(({ openTag }) => {
      const attrs = attributes(openTag);
      if (attrs.has('src')) return false;
      return JS_TYPES.has((attrs.get('type') ?? '').trim().toLowerCase());
    })
    .map(({ body }) => ({
      length: body.length,
      source: `'sha256-${createHash('sha256').update(body, 'utf8').digest('base64')}'`,
    }));
}

/** The line index of the placeholder, checked to be the only one and inside the panel location. */
function placeholderLine(lines) {
  const occurrences = lines.reduce((n, line) => n + line.split(PLACEHOLDER).length - 1, 0);
  if (occurrences !== 1) refuse(`nginx.conf holds ${PLACEHOLDER} ${occurrences} times, not once`);
  const index = lines.findIndex((line) => line.includes(PLACEHOLDER));
  const opens = lines.flatMap((line, i) => (PANEL_LOCATION.test(line) ? [i] : []));
  if (opens.length !== 1) refuse(`nginx.conf has ${opens.length} \`location = /visual-editor/panel\` blocks, not 1`);
  const open = opens[0];
  const close = lines.findIndex((line, i) => i > open && BLOCK_END.test(line));
  if (!(index > open && close > index)) {
    refuse(`${PLACEHOLDER} is on nginx.conf line ${index + 1}, outside \`location = /visual-editor/panel\` (lines ${open + 1}-${close + 1})`);
  }
  return index;
}

/** nginx.conf with the placeholder replaced by `source`. */
function render(conf, source) {
  return conf.replace(PLACEHOLDER, () => source);
}

/** The template for `conf` and the panel page `html`; throws Refused. */
function template(conf, html) {
  const found = inlineScripts(html);
  if (found.length !== 1) {
    refuse(`the panel page has ${found.length} executable inline scripts: ${found.length} != 1`);
  }
  const [{ source }] = found;
  const lines = conf.split('\n');
  const index = placeholderLine(lines);
  const written = render(conf, source);
  const out = written.split('\n');
  const changed = out.flatMap((line, i) => (line !== lines[i] ? [i + 1] : []));
  if (out.length !== lines.length || changed.length !== 1 || changed[0] !== index + 1) {
    refuse(`the template differs from nginx.conf on lines ${JSON.stringify(changed)}, not only line ${index + 1}`);
  }
  if (out[index] !== lines[index].split(PLACEHOLDER).join(source) || out[index].includes(PLACEHOLDER)) {
    refuse(`line ${index + 1} of the template does not carry ${source}`);
  }
  return { text: written, source, line: index + 1 };
}

function main(argv) {
  const argValue = (flag, fallback) => {
    const i = argv.indexOf(flag);
    return i >= 0 && argv[i + 1] ? argv[i + 1] : fallback;
  };
  const exportDir = resolve(argValue('--export-dir', join(frontendDir, 'out')));
  const nginxPath = resolve(argValue('--nginx', join(frontendDir, 'nginx.conf')));
  const outArg = argValue('--out', null);
  if (!outArg) refuse('--out <path> is required');
  const outPath = resolve(outArg);
  const page = join(exportDir, PANEL_PAGE);
  if (!existsSync(page)) refuse(`${page} not found: run \`next build\` first`);
  const result = template(readFileSync(nginxPath, 'utf8'), readFileSync(page, 'utf8'));
  mkdirSync(dirname(outPath), { recursive: true });
  writeFileSync(outPath, result.text);
  console.log(`panel-csp: ${page} has 1 inline script, ${result.source}; wrote ${outPath} (line ${result.line})`);
}

try {
  main(process.argv.slice(2));
} catch (error) {
  if (!(error instanceof Refused)) throw error;
  console.error(`panel-csp: refused: ${error.message}`);
  process.exit(1);
}
