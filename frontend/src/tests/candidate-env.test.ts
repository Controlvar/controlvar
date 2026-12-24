/**
 * @jest-environment node
 */
import { spawnSync } from "node:child_process";
import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";

/**
 * The candidate gate's Playwright config (tests/personas/agent/
 * candidates.config.ts) refuses to load, so no server starts and no request
 * is sent, unless PLAYWRIGHT_API_URL, PLAYWRIGHT_BASE_URL, PLAYWRIGHT_PORT and
 * POSTGRES_PORT are set, on loopback and off the development ports unless
 * GITHUB_ACTIONS is exactly "true" (candidate-env.ts). The same cases run
 * against the Python rule (stack_env.py) in
 * backend/tests/unit/personas/test_candidate_stack.py.
 *
 * Here, in Node because only Node runs the config: the rule on every shared
 * case, then the config itself, listed by Playwright (`--list` starts no
 * server and opens no browser): refused with the API URL unset, refused with
 * it on 127.0.0.1:8000 and GITHUB_ACTIONS unset, refused with DATABASE_URI on
 * 127.0.0.1:5432, refused when the staged
 * candidates are under frontend/, and, unplanted, listing exactly the one
 * `*.candidate.ts` staged for it. Then the default config, listed the same
 * way with CI as the job has it: it lists tests, and never a candidate.
 */

const AGENT = resolve(__dirname, "..", "..", "..", "tests", "personas", "agent");
const FRONTEND = resolve(__dirname, "..", "..");
const CLI = join(FRONTEND, "node_modules", "@playwright", "test", "cli.js");
const CONFIG = join(AGENT, "candidates.config.ts");
// Loaded at run time, not imported: the dashboard image copies only frontend/,
// and `next build` type-checks every .ts file under it (tsconfig.json's
// include), so an import from outside frontend/ fails that build with TS2307.
// candidate-env.ts is type-checked with the rest of tests/personas/agent by the
// last test in this file.
const { refusal } = require(join(AGENT, "candidate-env")) as {
  refusal: (env: Readonly<Record<string, string | undefined>>) => string | null;
};

interface Case {
  name: string;
  set: Record<string, string | null>;
  refused: string | null;
}
const CASES = JSON.parse(readFileSync(join(AGENT, "stack-env-cases.json"), "utf8")) as {
  base: Record<string, string>;
  cases: Case[];
};

function caseEnv(set: Record<string, string | null>): Record<string, string> {
  const env: Record<string, string> = { ...CASES.base };
  for (const [name, value] of Object.entries(set)) {
    if (value === null) delete env[name];
    else env[name] = value;
  }
  return env;
}

describe("the candidate stack variables (candidate-env.ts)", () => {
  it.each(CASES.cases.map((c) => [c.name, c] as const))("%s", (_name, c) => {
    expect(refusal(caseEnv(c.set))).toBe(c.refused);
  });
});

describe("candidates.config.ts", () => {
  // The config writes its results beside the stage (<root>/results), so the
  // stage is a directory inside this test's own.
  let root = "";
  let stage = "";

  beforeAll(() => {
    root = mkdtempSync(join(tmpdir(), "candidate-config-"));
    stage = join(root, "stage");
    mkdirSync(stage);
    const candidate =
      'import { test } from "@personas/fixture";\n' +
      'import { checkApiState } from "@personas/oracles";\n\n' +
      'test("a staged candidate", async ({ developer }) => {\n' +
      '  await checkApiState(developer.api, "probe.ready", { path: "/api/v1/auth/me", pick: "role" }, "DEVELOPER");\n' +
      "});\n";
    writeFileSync(join(stage, "1.candidate.ts"), candidate);
    writeFileSync(join(stage, "2.spec.ts"), candidate.replace("a staged candidate", "not a candidate"));
  });

  afterAll(() => {
    rmSync(root, { recursive: true, force: true });
  });

  /** `playwright test --list` under the config, with the shared base variables changed by `set`. */
  function list(set: Record<string, string | null>, candidates = stage) {
    const env: Record<string, string> = {
      PATH: process.env.PATH ?? "",
      HOME: root,
      CANDIDATES_DIR: candidates,
      CANDIDATE_REPORT: join(root, "report.json"),
      ...caseEnv(set),
    };
    delete env.GITHUB_ACTIONS;
    delete env.CI;
    const done = spawnSync(process.execPath, [CLI, "test", "--config", CONFIG, "--list"], {
      cwd: FRONTEND,
      // Only these variables: nothing of this process's own reaches the config.
      env: env as NodeJS.ProcessEnv,
      encoding: "utf8",
      timeout: 60_000,
    });
    return { status: done.status, output: `${done.stdout}${done.stderr}` };
  }

  it("refuses to load with PLAYWRIGHT_API_URL unset", () => {
    const { status, output } = list({ PLAYWRIGHT_API_URL: null });
    expect(status).not.toBe(0);
    expect(output).toContain("candidates.config.ts: refused: PLAYWRIGHT_API_URL is not set");
    expect(output).not.toContain("Listing tests");
  }, 60_000);

  it("refuses to load with the API on 127.0.0.1:8000 and GITHUB_ACTIONS unset", () => {
    const { status, output } = list({ PLAYWRIGHT_API_URL: "http://127.0.0.1:8000" });
    expect(status).not.toBe(0);
    expect(output).toContain("candidates.config.ts: refused: PLAYWRIGHT_API_URL port 8000 is a development port");
    expect(output).not.toContain("Listing tests");
  }, 60_000);

  it("refuses to load with DATABASE_URI on 127.0.0.1:5432", () => {
    const { status, output } = list({
      DATABASE_URI: "postgresql://postgres:postgres@127.0.0.1:5432/experimentation",
    });
    expect(status).not.toBe(0);
    expect(output).toContain("candidates.config.ts: refused: DATABASE_URI port 5432 is not POSTGRES_PORT 57800");
    expect(output).not.toContain("Listing tests");
  }, 60_000);

  it("refuses candidates staged anywhere under frontend/", () => {
    const { status, output } = list({}, join(FRONTEND, "tests", "e2e"));
    expect(status).not.toBe(0);
    expect(output).toContain("candidates.config.ts: refused: CANDIDATES_DIR is inside frontend/");
  }, 60_000);

  it("lists exactly the staged *.candidate.ts when every variable is good", () => {
    const { status, output } = list({});
    expect(status).toBe(0);
    expect(output).toContain("1.candidate.ts");
    expect(output).not.toContain("2.spec.ts");
    expect(output).toContain("Total: 1 test in 1 file");
  }, 60_000);
});

interface ListedSuite {
  file?: string;
  specs?: Array<{ file?: string; tests?: unknown[] }>;
  suites?: ListedSuite[];
}

/** Every file a JSON listing names, and how many tests it lists. */
function listed(suites: ListedSuite[]): { files: string[]; total: number } {
  const files: string[] = [];
  let total = 0;
  const walk = (suite: ListedSuite) => {
    if (suite.file) files.push(suite.file);
    for (const spec of suite.specs ?? []) {
      if (spec.file) files.push(spec.file);
      total += spec.tests?.length ?? 0;
    }
    for (const child of suite.suites ?? []) walk(child);
  };
  for (const suite of suites) walk(suite);
  return { files, total };
}

describe("the default Playwright config (frontend/playwright.config.ts)", () => {
  // It must never collect a candidate, with or without PERSONAS=1, and with CI
  // as the job running this test has it (this test never sets CI). A listing
  // starts no server; both URLs point at 127.0.0.1:1 so that nothing it loads
  // could reach a running stack, and every file it writes goes to `out`.
  let out = "";

  beforeAll(() => {
    out = mkdtempSync(join(tmpdir(), "default-list-"));
  });

  afterAll(() => {
    rmSync(out, { recursive: true, force: true });
  });

  function listDefault(personas: boolean) {
    const report = join(out, personas ? "personas-list.json" : "list.json");
    const env: Record<string, string | undefined> = {
      ...process.env,
      PLAYWRIGHT_API_URL: "http://127.0.0.1:1",
      PLAYWRIGHT_BASE_URL: "http://127.0.0.1:1",
      PLAYWRIGHT_JSON_OUTPUT_FILE: report,
      PERSONAS_REPORT: join(out, "persona-report.json"),
      PERSONAS_ORACLE_LOG: join(out, "oracle-log.jsonl"),
    };
    delete env.PERSONAS;
    if (personas) env.PERSONAS = "1";
    // Playwright refuses to collect inside a Jest worker's environment.
    for (const name of Object.keys(env)) {
      if (name.startsWith("JEST_")) delete env[name];
    }
    const done = spawnSync(process.execPath, [CLI, "test", "--list", "--reporter=json"], {
      cwd: FRONTEND,
      env: env as NodeJS.ProcessEnv,
      encoding: "utf8",
      timeout: 120_000,
    });
    expect(done.status === 0 ? "" : `${done.stderr}`.slice(0, 2000)).toBe("");
    expect(done.status).toBe(0);
    const parsed = JSON.parse(readFileSync(report, "utf8")) as {
      config?: { rootDir?: string };
      suites: ListedSuite[];
    };
    const rootDir = parsed.config?.rootDir ?? FRONTEND;
    const { files, total } = listed(parsed.suites);
    const candidates = files.filter(
      (file) =>
        file.endsWith(".candidate.ts") ||
        resolve(rootDir, file).startsWith(AGENT) ||
        resolve(FRONTEND, file).startsWith(AGENT),
    );
    return { total, candidates };
  }

  it("lists tests and no candidate, without PERSONAS and with PERSONAS=1", () => {
    const plain = listDefault(false);
    const personas = listDefault(true);
    console.log(`default config: ${plain.total} tests listed; with PERSONAS=1: ${personas.total}`);
    expect(plain.total).toBeGreaterThan(0);
    expect(personas.total).toBeGreaterThan(plain.total);
    expect(plain.candidates).toEqual([]);
    expect(personas.candidates).toEqual([]);
  }, 240_000);
});

describe("the gate's TypeScript", () => {
  // No other job type-checks tests/personas/agent: the config, candidate-env.ts
  // and every planted candidate of the selftest, against the helpers they call.
  it("type-checks under tests/personas/agent/tsconfig.json", () => {
    const done = spawnSync(
      process.execPath,
      [join(FRONTEND, "node_modules", "typescript", "bin", "tsc"), "--noEmit", "-p", join(AGENT, "tsconfig.json")],
      { cwd: FRONTEND, encoding: "utf8", timeout: 120_000 },
    );
    expect(`${done.stdout}${done.stderr}`).toBe("");
    expect(done.status).toBe(0);
  }, 120_000);
});
