// Builds the files the package ships, from src/ (esbuild, bundled):
//
//   dist/controlvar-visual.js         the classic script a site loads with <script src>
//                                     (an IIFE: no import, no export, no globals but
//                                     window.controlvar)
//   dist/index.mjs                    the ESM entry, for a site that bundles it
//   dist/controlvar-visual-editor.js  the visual editor's picker, which the classic
//                                     script loads from beside itself once the
//                                     editor's panel has opened (an IIFE)
//   dist/editor.mjs                   the picker's ESM entry
//
// dist/ is emptied first, and the build fails unless every file exists after.
import { build } from "esbuild";
import { existsSync, rmSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const root = join(dirname(fileURLToPath(import.meta.url)), "..");
const dist = join(root, "dist");

const OUTPUTS = {
  classic: join(dist, "controlvar-visual.js"),
  esm: join(dist, "index.mjs"),
  editorClassic: join(dist, "controlvar-visual-editor.js"),
  editorEsm: join(dist, "editor.mjs"),
};

rmSync(dist, { recursive: true, force: true });

const common = {
  absWorkingDir: root,
  bundle: true,
  platform: "browser",
  target: ["es2019"],
  legalComments: "none",
  logLevel: "warning",
};

await build({ ...common, entryPoints: ["src/classic.ts"], format: "iife", outfile: OUTPUTS.classic });
await build({ ...common, entryPoints: ["src/index.ts"], format: "esm", outfile: OUTPUTS.esm });
await build({ ...common, entryPoints: ["src/editor-classic.ts"], format: "iife", outfile: OUTPUTS.editorClassic });
await build({ ...common, entryPoints: ["src/editor.ts"], format: "esm", outfile: OUTPUTS.editorEsm });

for (const file of Object.values(OUTPUTS)) {
  if (!existsSync(file)) {
    throw new Error(`the build did not write ${file}`);
  }
}
