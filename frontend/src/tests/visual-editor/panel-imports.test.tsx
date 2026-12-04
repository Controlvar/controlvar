/**
 * The visual editor's panel imports nothing from the dashboard's API client,
 * its contexts or its in-app navigation, directly or through anything it
 * imports (#1545). The ESLint fence (eslint.config.mjs) sees only the panel's
 * own import lines; this sees the whole graph: each of those modules is
 * replaced by a factory that throws, then the panel page and every file under
 * src/visual-editor/ are required and the page is rendered.
 */
import fs from "fs";
import path from "path";

const SRC = path.join(__dirname, "..", "..");
const CONTEXTS_DIR = path.join(SRC, "contexts");
const PANEL_DIR = path.join(SRC, "visual-editor");
const PANEL_PAGE = path.join(SRC, "pages", "visual-editor", "panel.tsx");

/** The dashboard's contexts, listed from the directory. */
function contexts(): string[] {
  return fs
    .readdirSync(CONTEXTS_DIR)
    .filter((name) => /\.tsx?$/.test(name) && !/\.test\.tsx?$/.test(name))
    .map((name) => name.replace(/\.tsx?$/, ""));
}

/** Every file under src/visual-editor/. */
function panelFiles(dir = PANEL_DIR): string[] {
  return fs.readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) return panelFiles(full);
    return /\.tsx?$/.test(entry.name) ? [full] : [];
  });
}

function fence(): void {
  jest.doMock("@/services/api", () => {
    throw new Error("PANEL-IMPORTED-API");
  });
  for (const name of contexts()) {
    jest.doMock(`@/contexts/${name}`, () => {
      throw new Error(`PANEL-IMPORTED-CONTEXT ${name}`);
    });
  }
  jest.doMock("next/link", () => {
    throw new Error("PANEL-IMPORTED next/link");
  });
  jest.doMock("next/router", () => {
    throw new Error("PANEL-IMPORTED next/router");
  });
}

/** Each of `files` required in a module registry of its own; the errors, by file. */
function requireEach(files: string[]): string[] {
  const failed: string[] = [];
  for (const file of files) {
    jest.isolateModules(() => {
      try {
        require(file);
      } catch (error) {
        failed.push(`${path.relative(SRC, file)}: ${(error as Error).message}`);
      }
    });
  }
  return failed;
}

/** The rule builder's body, which the panel imports by its path (#1545). */
const BUILDER_CORE = path.join(SRC, "components", "targeting", "TargetingRuleBuilderCore.tsx");

/** The panel's design steps and Start, by the name its steps list shows. */
const DESIGN_STEPS = ["Who can join", "Split", "Metrics", "Start"];

/**
 * Opens the panel in a registry of its own, with a session whose design the
 * steps read, goes to `step`, and in Who can join adds a condition on a saved
 * segment (the builder's core, a condition row and the segment picker). What
 * rendered: the step's heading, a condition row, a segment picker.
 */
async function renderStep(step: string): Promise<Record<string, boolean>> {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  const container = document.createElement("div");
  document.body.appendChild(container);
  const found: Record<string, boolean> = {};
  await jest.isolateModulesAsync(async () => {
    const React = require("react");
    const { createRoot } = require("react-dom/client");
    const { PanelApp } = require(path.join(PANEL_DIR, "PanelApp"));
    const envs = require(path.join(__dirname, "panel-env"));
    const opened = envs.sessionBody({
      expires_at: "2099-01-01T00:00:00Z",
      experiment: {
        id: "0d9c2b8e-7f3a-4c5b-9a1e-2f6d8c4b3a10",
        name: "Homepage headline",
        pages: [],
        design_etag: "e".repeat(64),
        variants: [
          { id: "v-control", name: "Control", is_control: true, traffic_allocation: 50, visual_changes: null },
          { id: "v-b", name: "Variant B", is_control: false, traffic_allocation: 50, visual_changes: null },
        ],
        targeting_rules: null,
        metrics: [{ id: "m-1", name: "Purchases", event_name: "purchase", metric_type: "conversion", is_primary: true }],
        goals: [],
        mutual_exclusion_group: null,
        holdout: { percentage: 5 },
        capabilities: { balance_within: false, country: false },
      },
    });
    const segments = [{ id: "11111111-1111-4111-8111-111111111111", name: "Returning buyers", kind: "rules", rules_valid: true }];
    const t = envs.makeEnv((call: { method: string; path: string }) => {
      if (call.method === "POST") return { status: 201, body: opened };
      if (call.path.endsWith("/segments")) return { status: 200, body: segments };
      return { status: 200, body: opened };
    });
    const root = createRoot(container);
    const flush = async () => {
      for (let i = 0; i < 10; i += 1) await Promise.resolve();
    };
    await React.act(async () => {
      root.render(React.createElement(PanelApp, { env: t.env }));
    });
    await React.act(async () => {
      t.self.dispatchEvent(envs.message(envs.claimMessage(), envs.SITE, t.parent));
      await flush();
    });
    const button = Array.from(container.querySelectorAll("nav button")).find((b) =>
      (b as HTMLElement).textContent?.endsWith(`. ${step}`),
    ) as HTMLButtonElement | undefined;
    await React.act(async () => {
      button?.click();
    });
    found.step = Array.from(container.querySelectorAll("h3")).some((h) => h.textContent === step);
    if (step === "Who can join") {
      await React.act(async () => {
        (container.querySelector('[data-testid="add-group"]') as HTMLButtonElement | null)?.click();
      });
      found.condition = container.querySelector('[data-testid="condition-row"]') !== null;
      const detail = container.querySelector('[data-testid="condition-detail"]') as HTMLSelectElement | null;
      await React.act(async () => {
        if (detail) {
          const setValue = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, "value")?.set;
          setValue?.call(detail, "segment");
          detail.dispatchEvent(new Event("change", { bubbles: true }));
        }
        await flush();
      });
      found.segment = container.querySelector('[data-testid="segment-picker"]') !== null;
    }
    await React.act(async () => {
      root.unmount();
    });
  });
  container.remove();
  return found;
}

beforeEach(() => {
  jest.resetModules();
  fence();
});

afterEach(() => {
  jest.dontMock("@/services/api");
  for (const name of contexts()) jest.dontMock(`@/contexts/${name}`);
  jest.dontMock("next/link");
  jest.dontMock("next/router");
});

describe("C6: the panel imports no dashboard client, context or in-app navigation", () => {
  it("lists the dashboard's contexts and the panel's files", () => {
    expect(contexts().length).toBeGreaterThanOrEqual(6);
    expect(panelFiles().length).toBeGreaterThanOrEqual(1);
  });

  it("requires the panel page and every panel file with those modules throwing", () => {
    expect(requireEach([PANEL_PAGE, ...panelFiles()])).toEqual([]);
  });

  it("renders the panel page with those modules throwing", async () => {
    (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
    const container = document.createElement("div");
    document.body.appendChild(container);
    const found: Record<string, boolean> = {};
    await jest.isolateModulesAsync(async () => {
      // React, the renderer and the page from one registry, so the page's hooks
      // run on the renderer's React.
      const React = require("react");
      const { createRoot } = require("react-dom/client");
      const Page = require(PANEL_PAGE).default;
      const { PANEL_TEST_ID, PANEL_READY_TEST_ID } = require(path.join(PANEL_DIR, "PanelApp"));
      const root = createRoot(container);
      await React.act(async () => {
        root.render(React.createElement(Page));
      });
      found.panel = container.querySelector(`[data-testid="${PANEL_TEST_ID}"]`) !== null;
      found.ready = container.querySelector(`[data-testid="${PANEL_READY_TEST_ID}"]`) !== null;
      await React.act(async () => {
        root.unmount();
      });
    });
    container.remove();
    expect(found).toEqual({ panel: true, ready: true });
  });

  it("requires the rule builder's core by its path with those modules throwing", () => {
    expect(requireEach([BUILDER_CORE])).toEqual([]);
  });

  it("renders Who can join, its builder and a segment row, with those modules throwing", async () => {
    expect(await renderStep("Who can join")).toEqual({ step: true, condition: true, segment: true });
  });

  it.each(DESIGN_STEPS.filter((step) => step !== "Who can join"))("renders the %s step with those modules throwing", async (step) => {
    expect(await renderStep(step)).toEqual({ step: true });
  });

  it("fires on a file that imports the dashboard's API client (positive control)", () => {
    const fixture = path.join(__dirname, "imports-api.fixture.ts");
    expect(requireEach([fixture])).toEqual([`tests/visual-editor/imports-api.fixture.ts: PANEL-IMPORTED-API`]);
  });
});
