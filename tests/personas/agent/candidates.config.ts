import { relative, resolve } from "node:path";
import { defineConfig, devices } from "@playwright/test";
import { refusal } from "./candidate-env";

/**
 * The Playwright configuration of the candidate gate (reproduce.py), and of
 * nothing else: one candidate test, staged by the gate in a directory of its
 * own (CANDIDATES_DIR), run against a stack started by stack.sh.
 *
 * It is not frontend/playwright.config.ts, which collects every `*.spec.ts`
 * under frontend/tests/e2e: a candidate is never committed or copied there
 * (CANDIDATES_DIR anywhere under frontend/ is refused below), and its file
 * name ends in `.candidate.ts`, which no project of that config matches.
 *
 * Nothing has a default. Before anything else, it refuses to load unless
 * PLAYWRIGHT_API_URL, PLAYWRIGHT_BASE_URL, PLAYWRIGHT_PORT and POSTGRES_PORT
 * are set, on loopback and off the development ports (candidate-env.ts), so
 * no server starts and no request is sent. It starts the dashboard's static
 * server on PLAYWRIGHT_PORT itself and never reuses one: a port already in
 * use fails the run. Retries are 0 here and on the gate's command line; the
 * gate reads a second attempt in the report as BROKEN_REPRO.
 *
 * A candidate imports only `@personas/fixture` and `@personas/oracles`
 * (tsconfig.json beside this file maps both), wherever it is staged.
 */

const refused = refusal(process.env);
if (refused) {
  throw new Error(`candidates.config.ts: refused: ${refused}`);
}
const stage = process.env.CANDIDATES_DIR;
if (!stage) {
  throw new Error("candidates.config.ts: refused: CANDIDATES_DIR is not set");
}
const FRONTEND = resolve(__dirname, "..", "..", "..", "frontend");
const STAGE = resolve(stage);
const inside = relative(FRONTEND, STAGE);
if (!inside.startsWith("..") && !inside.startsWith("/")) {
  throw new Error("candidates.config.ts: refused: CANDIDATES_DIR is inside frontend/");
}

const PORT = Number(process.env.PLAYWRIGHT_PORT);
const BASE_URL = (process.env.PLAYWRIGHT_BASE_URL as string).replace(/\/+$/, "");
const API_URL = (process.env.PLAYWRIGHT_API_URL as string).replace(/\/+$/, "");
const OUTPUT = resolve(STAGE, "..", "results");

export default defineConfig({
  testDir: STAGE,
  testMatch: /\.candidate\.ts$/,
  tsconfig: "./tsconfig.json",
  fullyParallel: false,
  workers: 1,
  forbidOnly: true,
  retries: 0,
  timeout: 120_000,
  expect: { timeout: 10_000 },
  reporter: [["json", { outputFile: process.env.CANDIDATE_REPORT ?? resolve(OUTPUT, "report.json") }]],
  use: {
    baseURL: BASE_URL,
    headless: true,
    screenshot: "off",
    video: "off",
    trace: "off",
    actionTimeout: 15_000,
    navigationTimeout: 30_000,
  },
  projects: [{ name: "candidates", use: { ...devices["Desktop Chrome"] } }],
  webServer: {
    command: `node tests/e2e/static-server.mjs --port ${PORT} --api ${API_URL}`,
    cwd: FRONTEND,
    url: BASE_URL,
    reuseExistingServer: false,
    timeout: 60_000,
    stdout: "pipe",
    stderr: "pipe",
  },
  outputDir: OUTPUT,
});
