import { useEffect, useRef, useState, type ReactNode } from "react";
import { describeChange } from "@/components/experiments/visualDraft";
import {
  changeFor,
  changeKey,
  contrastProblem,
  hideChange,
  imageChange,
  imageDescribed,
  linkChange,
  onExperimentPage,
  outcomesFor,
  sameChanges,
  spacingRefused,
  STYLE_FIELDS,
  styleChange,
  textChanges,
  type Change,
  type StyleField,
} from "./changes";
import type { PanelController, PanelState, PickedElement } from "./controller";
import {
  ACTIONS_LABEL,
  BACK_TO_EDITING,
  BACKGROUND_UNKNOWN_TEXT,
  CHANGE_LINK,
  CHANGES_HEADING,
  contrastText,
  CONTROL_TEXT,
  DECORATIVE_LABEL,
  DESCRIBE_IMAGE_TEXT,
  EDIT_TEXT,
  HIDE,
  IMAGE_ADDRESS_LABEL,
  IMAGE_DESCRIPTION_LABEL,
  LABEL_PAIRED_TEXT,
  LINK_ADDRESS_LABEL,
  NO_CHANGES_TEXT,
  NOT_FOUND_TEXT,
  NOT_HERE_TEXT,
  NOT_SHOWN_TEXT,
  NOT_UNIQUE_TEXT,
  PARTS_TEXT,
  PICK_IT_AGAIN,
  REDO,
  REMOVE,
  REPLACE_IMAGE,
  RUNS_HERE_TEXT,
  SAVE,
  SAVE_FAILED_TEXT,
  SAVED_TEXT,
  SAVING_TEXT,
  SEE_AS_VISITOR,
  SPACING_REFUSED_TEXT,
  STYLE,
  STYLE_LABELS,
  TEXT_LABEL,
  UNDO,
  VARIANT_LABEL,
} from "./texts";

type Open = Extract<PanelState, { phase: "open" }>;
type Action = "text" | "image" | "link" | "style";

const BUTTON = "rounded border border-gray-500 bg-white px-3 py-1 text-sm text-gray-900 hover:bg-gray-100 disabled:opacity-50";
const PRIMARY = "rounded bg-blue-700 px-3 py-1 text-sm text-white hover:bg-blue-800 disabled:opacity-50";
const FIELD = "mt-1 block w-full rounded border border-gray-500 px-2 py-1 text-sm text-gray-900";
const LABEL = "mt-2 block text-sm text-gray-900";

/** The element picked for a change, when one of the actions may apply to it. */
function canChange(picked: PickedElement | null): picked is PickedElement {
  return picked !== null && picked.matches === 1;
}

/** Edit text: refused for an element holding other parts; pairs the label for screen readers. */
function TextAction({ picked, list, disabled, controller }: ActionProps) {
  if (!picked.text_only) return <p className="mt-2 text-sm text-gray-900">{PARTS_TEXT}</p>;
  const current = changeFor(list, picked.selector, "set_text");
  const value = current && current.op === "set_text" ? current.text : picked.text;
  return (
    <div>
      <label className={LABEL}>
        {TEXT_LABEL}
        <input
          type="text"
          className={FIELD}
          value={value}
          readOnly={disabled}
          onChange={(event) => controller.edit(textChanges(picked, event.target.value), { coalesce: `text ${picked.selector}` })}
        />
      </label>
      {typeof picked.attributes["aria-label"] === "string" ? (
        <p className="mt-1 text-sm text-gray-700">{LABEL_PAIRED_TEXT}</p>
      ) : null}
    </div>
  );
}

/** Replace image: an address, and a description or "decorative". */
function ImageAction({ picked, list, disabled, controller }: ActionProps) {
  const current = changeFor(list, picked.selector, "set_image");
  const src = current && current.op === "set_image" ? current.src : "";
  const alt = current && current.op === "set_image" ? current.alt : null;
  const decorative = alt === "";
  const commit = (next: { src?: string; description?: string; decorative?: boolean }) =>
    controller.edit(
      [
        imageChange(
          picked,
          next.src ?? src,
          (next.description ?? alt ?? "") === "" ? null : (next.description ?? alt ?? ""),
          next.decorative ?? decorative,
        ),
      ],
      { coalesce: `image ${picked.selector}` },
    );
  return (
    <div>
      <label className={LABEL}>
        {IMAGE_ADDRESS_LABEL}
        <input type="text" className={FIELD} value={src} readOnly={disabled} onChange={(event) => commit({ src: event.target.value })} />
      </label>
      <label className={LABEL}>
        {IMAGE_DESCRIPTION_LABEL}
        <input
          type="text"
          className={FIELD}
          value={decorative ? "" : (alt ?? "")}
          readOnly={disabled || decorative}
          onChange={(event) => commit({ description: event.target.value })}
        />
      </label>
      <label className="mt-2 flex items-center gap-2 text-sm text-gray-900">
        <input type="checkbox" checked={decorative} disabled={disabled} onChange={(event) => commit({ decorative: event.target.checked })} />
        {DECORATIVE_LABEL}
      </label>
    </div>
  );
}

/** Change link: the address the link opens. */
function LinkAction({ picked, list, disabled, controller }: ActionProps) {
  const current = changeFor(list, picked.selector, "set_attribute", "href");
  const value = current && current.op === "set_attribute" ? current.value : "";
  return (
    <label className={LABEL}>
      {LINK_ADDRESS_LABEL}
      <input
        type="text"
        className={FIELD}
        value={value}
        readOnly={disabled}
        onChange={(event) => controller.edit([linkChange(picked, event.target.value)], { coalesce: `link ${picked.selector}` })}
      />
    </label>
  );
}

/** Style: colour, background, size, weight, alignment and spacing, with the contrast check. */
function StyleAction({ picked, list, disabled, controller }: ActionProps) {
  const current = changeFor(list, picked.selector, "set_style");
  const styles = current && current.op === "set_style" ? current.styles : {};
  const values = Object.fromEntries(STYLE_FIELDS.map(([field, property]) => [field, styles[property] ?? ""])) as Record<StyleField, string>;
  const commit = (field: StyleField, value: string) => {
    const next = styleChange(picked, { ...values, [field]: value });
    if (next === null) {
      if (current) controller.remove(changeKey(current));
      return;
    }
    controller.edit([next], { coalesce: `style ${picked.selector}` });
  };
  const contrast =
    values.colour.trim() === "" ? null : contrastProblem(values.colour, values.background.trim() || (picked.styles["background-color"] ?? ""));
  return (
    <div>
      {STYLE_FIELDS.map(([field]) => (
        <label key={field} className={LABEL}>
          {STYLE_LABELS[field]}
          <input
            type="text"
            className={FIELD}
            value={values[field]}
            placeholder={field === "colour" ? (picked.styles.color ?? "") : undefined}
            readOnly={disabled}
            onChange={(event) => commit(field, event.target.value)}
          />
        </label>
      ))}
      {contrast === "unknown" ? <p className="mt-1 text-sm text-gray-900">{BACKGROUND_UNKNOWN_TEXT}</p> : null}
      {contrast !== null && contrast !== "unknown" ? (
        <p className="mt-1 text-sm text-gray-900" data-testid="visual-editor-contrast">
          {contrastText(contrast.ratio)}
        </p>
      ) : null}
    </div>
  );
}

interface ActionProps {
  picked: PickedElement;
  list: Change[];
  disabled: boolean;
  controller: PanelController;
}

/** The actions that fit the picked element: only those, and none for an element several match. */
function PickActions({ picked, list, disabled, controller }: ActionProps) {
  const [action, setAction] = useState<Action | null>(null);
  useEffect(() => setAction(null), [picked.selector]);
  if (!canChange(picked)) return <p className="mt-3 text-sm text-gray-900">{NOT_UNIQUE_TEXT}</p>;
  const props = { picked, list, disabled, controller };
  const choice = (which: Action, label: string) => (
    <button type="button" className={`mr-2 mt-2 ${BUTTON}`} aria-pressed={action === which} disabled={disabled} onClick={() => setAction(which)}>
      {label}
    </button>
  );
  return (
    <div className="mt-3">
      <div role="group" aria-label={ACTIONS_LABEL}>
        {choice("text", EDIT_TEXT)}
        {picked.tag === "img" ? choice("image", REPLACE_IMAGE) : null}
        {picked.tag === "a" || picked.tag === "area" ? choice("link", CHANGE_LINK) : null}
        {choice("style", STYLE)}
        <button type="button" className={`mr-2 mt-2 ${BUTTON}`} disabled={disabled} onClick={() => controller.edit([hideChange(picked)])}>
          {HIDE}
        </button>
      </div>
      {action === "text" ? <TextAction {...props} /> : null}
      {action === "image" ? <ImageAction {...props} /> : null}
      {action === "link" ? <LinkAction {...props} /> : null}
      {action === "style" ? <StyleAction {...props} /> : null}
    </div>
  );
}

/**
 * The Changes step (#1545): the variant to change, the pick's actions, the
 * variant's list of changes with what the page made of each, Undo and Redo,
 * [See it as a visitor], Save and its status, and whether the page is one of
 * the experiment's pages. `picking` is the page-picking section, shown in the
 * step. Without variants it is only that section.
 */
export function ChangesStep({ state, controller, picking }: { state: Open; controller: PanelController; picking: ReactNode }) {
  const status = useRef<HTMLParagraphElement>(null);
  const alert = useRef<HTMLParagraphElement>(null);
  useEffect(() => {
    if (state.error !== null || state.readOnly !== null) alert.current?.focus();
  }, [state.error, state.readOnly]);
  useEffect(() => {
    if (state.saving) status.current?.focus();
  }, [state.saving]);

  if (state.variants.length === 0) return <>{picking}</>;
  const variant = state.variants.find((v) => v.id === state.selected) ?? null;
  const onControl = variant === null || variant.isControl;
  const list = variant !== null && !onControl ? (state.drafts[variant.id] ?? []) : [];
  const disabled = state.readOnly !== null || state.saving;
  const dirty = variant !== null && !onControl && !sameChanges(list, variant.changes);
  const described = list.every(imageDescribed);
  const spacingOk = !list.some(spacingRefused);
  const outcomes = outcomesFor(state.report, list.length);
  const onPage = state.report === null ? null : onExperimentPage(state.report.origin, state.report.path, state.pages);
  const words = state.saving ? SAVING_TEXT : state.saveFailed ? SAVE_FAILED_TEXT : !dirty && !onControl ? SAVED_TEXT : "";

  return (
    <section aria-labelledby="visual-editor-changes" className="mt-4">
      <h3 id="visual-editor-changes" className="text-sm font-semibold">
        {CHANGES_HEADING}
      </h3>
      <label className={LABEL}>
        {VARIANT_LABEL}
        <select
          className={FIELD}
          value={state.selected ?? ""}
          disabled={state.saving}
          onChange={(event) => controller.selectVariant(event.target.value)}
        >
          {state.variants.map((v) => (
            <option key={v.id} value={v.id}>
              {v.name}
            </option>
          ))}
        </select>
      </label>
      {onControl ? <p className="mt-2 text-sm text-gray-900">{CONTROL_TEXT}</p> : null}
      {picking}
      {!onControl ? (
        <form onSubmit={(event) => event.preventDefault()} noValidate aria-labelledby="visual-editor-changes">
          {state.picked !== null ? (
            <PickActions picked={state.picked as PickedElement} list={list} disabled={disabled || state.visitor} controller={controller} />
          ) : null}
          {list.length === 0 ? (
            <p className="mt-3 text-sm text-gray-700">{NO_CHANGES_TEXT}</p>
          ) : (
            <ul className="mt-3 space-y-2" aria-label={`${CHANGES_HEADING}: ${variant?.name ?? ""}`}>
              {list.map((change, index) => {
                const outcome = outcomes[index];
                const said = describeChange(change);
                return (
                  <li key={changeKey(change)} className="text-sm text-gray-900">
                    <span>{said}</span>
                    {outcome === "not_found" ? <span className="block text-gray-900">{NOT_FOUND_TEXT}</span> : null}
                    {outcome !== undefined && outcome !== "applied" && outcome !== "not_found" ? (
                      <span className="block text-gray-900">{NOT_SHOWN_TEXT}</span>
                    ) : null}
                    {outcome === "not_found" ? (
                      <button type="button" className={`mr-2 mt-1 ${BUTTON}`} disabled={disabled} onClick={() => controller.pickAgain(index)}>
                        {PICK_IT_AGAIN}
                      </button>
                    ) : null}
                    <button
                      type="button"
                      className={`mt-1 ${BUTTON}`}
                      aria-label={`${REMOVE}: ${said}`}
                      disabled={disabled}
                      onClick={() => controller.remove(changeKey(change))}
                    >
                      {REMOVE}
                    </button>
                  </li>
                );
              })}
            </ul>
          )}
          <div className="mt-3">
            <button
              type="submit"
              className={`mr-2 ${PRIMARY}`}
              disabled={disabled || !dirty || !described || !spacingOk}
              onClick={(event) => controller.save(event.nativeEvent)}
            >
              {SAVE}
            </button>
            <button type="button" className={`mr-2 ${BUTTON}`} disabled={disabled || (state.past[variant.id] ?? []).length === 0} onClick={() => controller.undo()}>
              {UNDO}
            </button>
            <button type="button" className={`mr-2 ${BUTTON}`} disabled={disabled || (state.future[variant.id] ?? []).length === 0} onClick={() => controller.redo()}>
              {REDO}
            </button>
            <button type="button" className={BUTTON} aria-pressed={state.visitor} onClick={() => controller.seeAsVisitor(!state.visitor)}>
              {state.visitor ? BACK_TO_EDITING : SEE_AS_VISITOR}
            </button>
          </div>
          {!described ? <p className="mt-2 text-sm text-gray-900">{DESCRIBE_IMAGE_TEXT}</p> : null}
          {!spacingOk ? (
            <p className="mt-2 text-sm text-gray-900" data-testid="visual-editor-spacing-refused">
              {SPACING_REFUSED_TEXT}
            </p>
          ) : null}
          <p ref={status} tabIndex={-1} aria-live="polite" className="mt-2 text-sm text-gray-700 focus:outline-none" data-testid="visual-editor-save-status">
            {words}
          </p>
        </form>
      ) : null}
      {state.error !== null || state.readOnly !== null ? (
        <p ref={alert} role="alert" tabIndex={-1} className="mt-2 text-sm text-red-800 focus:outline-none">
          {state.readOnly ?? state.error}
        </p>
      ) : null}
      {onPage === true ? <p className="mt-3 text-sm text-gray-700">{RUNS_HERE_TEXT}</p> : null}
      {onPage === false ? <p className="mt-3 text-sm text-gray-900">{NOT_HERE_TEXT}</p> : null}
    </section>
  );
}
