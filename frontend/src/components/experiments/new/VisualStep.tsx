import React, { useEffect, useRef, useState } from 'react';
import { checkPageOrigins, type PageOriginsAnswer } from '@/services/visualOrigins';
import type { ExperimentFormAction, ExperimentFormState } from './formState';
import { wizardInputClass } from './fieldStyles';

/** A box the step's refusal is about gets a red border. */
function boxClass(invalid: boolean): string {
  return invalid ? `${wizardInputClass} border-red-700` : wizardInputClass;
}

/** The Visual card and its step's words (#1545). */
export const VISUAL_STEP_COPY = {
  label: 'Visual',
  /** The badge beside the card's name: the visual editor is beta. */
  beta: 'Beta',
  description:
    'Change text, images and styles on a page of your site in the visual editor. Your developer adds one line to the site once.',
  name: 'Name',
  page: 'Page address',
  pageHelp: 'The page of your site the experiment changes, starting with https:// (or http:// for a local site).',
  note: 'You choose who can join, the split and what to measure in the editor, on your page.',
  create: 'Create and open the editor',
} as const;

/**
 * The server's words when it would not open the editor on the page's site, or
 * null: a site the server does not accept, or a server whose own setting stops
 * the editor on every site. Anything else, a failed check included, says
 * nothing: the create is never stopped for it.
 */
export function pageWarning(answer: PageOriginsAnswer): string | null {
  if (answer.state !== 'ok') return typeof answer.detail === 'string' && answer.detail !== '' ? answer.detail : null;
  const one = answer.origins[0];
  if (one === undefined || one.allowed !== false) return null;
  return typeof one.detail === 'string' && one.detail !== '' ? one.detail : null;
}

interface VisualStepProps {
  state: ExperimentFormState;
  dispatch: React.Dispatch<ExperimentFormAction>;
  /** Why the create failed, in the API's words, or null. */
  createError: string | null;
  /** The control a refusal of the step is about, so the form can focus it. */
  problemField: 'name' | 'page' | null;
}

/**
 * Guided setup's step for a visual experiment (#1545): the name and the page.
 * When the page box is left holding an address, the server is asked once
 * whether the editor can open on its site; if not, its words show as a
 * warning, and the experiment can still be created.
 */
export function VisualStep({ state, dispatch, createError, problemField }: VisualStepProps) {
  const [warning, setWarning] = useState<string | null>(null);
  const checked = useRef<string | null>(null);
  const request = useRef(0);
  const errorRef = useRef<HTMLParagraphElement>(null);

  useEffect(() => {
    if (createError !== null) errorRef.current?.focus();
  }, [createError]);

  useEffect(() => {
    if (problemField !== null) document.getElementById(`visual-${problemField}`)?.focus();
  }, [problemField]);

  useEffect(
    () => () => {
      request.current += 1;
    },
    [],
  );

  const page = state.visualPage ?? '';

  const check = async () => {
    const value = page.trim();
    if (value === '' || value === checked.current) return;
    checked.current = value;
    const mine = ++request.current;
    let shown: string | null = null;
    try {
      shown = pageWarning(await checkPageOrigins([value]));
    } catch {
      shown = null;
    }
    if (mine === request.current) setWarning(shown);
  };

  return (
    <div className="space-y-4" data-testid="visual-step">
      <div>
        <label htmlFor="visual-name" className="block text-sm font-medium text-slate-700 mb-1">
          {VISUAL_STEP_COPY.name} <span className="text-red-700">*</span>
        </label>
        <input
          id="visual-name"
          type="text"
          value={state.name}
          onChange={(e) => dispatch({ type: 'setName', name: e.target.value })}
          required
          className={boxClass(problemField === 'name')}
          aria-invalid={problemField === 'name' || undefined}
          aria-describedby={problemField === 'name' ? 'wizard-step-error' : undefined}
          data-testid="visual-name"
        />
      </div>
      <div>
        <label htmlFor="visual-page" className="block text-sm font-medium text-slate-700 mb-1">
          {VISUAL_STEP_COPY.page} <span className="text-red-700">*</span>
        </label>
        <input
          id="visual-page"
          type="url"
          inputMode="url"
          value={page}
          onChange={(e) => {
            dispatch({ type: 'setVisualPage', page: e.target.value });
            // The answer was for the address as it was; the box is asked about again when left.
            setWarning(null);
            checked.current = null;
          }}
          onBlur={() => void check()}
          required
          className={boxClass(problemField === 'page')}
          aria-invalid={problemField === 'page' || undefined}
          aria-describedby={`visual-page-help${problemField === 'page' ? ' wizard-step-error' : ''}${
            warning !== null ? ' visual-page-warning' : ''
          }`}
          data-testid="visual-page"
        />
        <p id="visual-page-help" className="mt-1 text-sm text-slate-600">
          {VISUAL_STEP_COPY.pageHelp}
        </p>
        <p
          id="visual-page-warning"
          role="status"
          className="mt-1 text-sm text-amber-900 break-words"
          data-testid="visual-page-warning"
        >
          {warning ?? ''}
        </p>
      </div>
      <p className="text-sm text-slate-700" data-testid="visual-step-note">
        {VISUAL_STEP_COPY.note}
      </p>
      {createError !== null && (
        <p
          ref={errorRef}
          role="alert"
          tabIndex={-1}
          className="rounded-lg bg-red-50 border border-red-200 p-3 text-sm text-red-700 break-words focus:outline-none"
          data-testid="visual-create-error"
        >
          {createError}
        </p>
      )}
    </div>
  );
}
