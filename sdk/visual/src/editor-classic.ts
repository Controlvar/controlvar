/**
 * The picker's classic file (dist/controlvar-visual-editor.js). The visual
 * script loads it from beside itself once the visual editor's panel has
 * opened on the page, never on a visitor's page view. It only leaves the
 * picker's factory where the visual script takes it (editor-global.ts).
 */
import { EDITOR_GLOBAL } from "./editor-global";
import { createPicker } from "./picker";

(window as unknown as Record<string, unknown>)[EDITOR_GLOBAL] = createPicker;
