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

  it("fires on a file that imports the dashboard's API client (positive control)", () => {
    const fixture = path.join(__dirname, "imports-api.fixture.ts");
    expect(requireEach([fixture])).toEqual([`tests/visual-editor/imports-api.fixture.ts: PANEL-IMPORTED-API`]);
  });
});
