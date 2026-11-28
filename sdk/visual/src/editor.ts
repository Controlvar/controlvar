/**
 * The picker's ESM entry (dist/editor.mjs, `@controlvar/visual/editor`), for a
 * site that bundles the script itself. Sites that paste the snippet get the
 * picker's classic file instead (dist/controlvar-visual-editor.js, built from
 * editor-classic.ts), which the visual script loads when the editor opens.
 */
export { createPicker, pickedOf, PICKER_SENDS, type Picked, type Picker } from "./picker";
export { selectorFor } from "./selector";
