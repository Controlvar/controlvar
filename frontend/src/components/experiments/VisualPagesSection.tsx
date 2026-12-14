import React from 'react';
import type { Experiment } from '@/types/experiments';
import {
  VISUAL_SECTION_COPY,
  describeChange,
  describePage,
  isVisualExperiment,
  pageChangesReadOnly,
  pageHosts,
  readChanges,
  readEditorUrl,
  readPages,
} from '@/components/experiments/visualDraft';
import { OffSiteWarnings } from '@/components/experiments/OffSiteWarnings';
import { VisualPreviewControls } from '@/components/experiments/VisualPreviewControls';
import { SiteOrigins } from '@/components/experiments/SiteOrigins';
import { WebsiteKeys } from '@/components/experiments/WebsiteKeys';
import { OpenVisualEditor } from '@/components/experiments/OpenVisualEditor';

/** `loading` and `error`: the page is reading the experiment again (after Reload). */
export type VisualSectionStatus = 'ready' | 'loading' | 'error';

interface VisualPagesSectionProps {
  experiment: Experiment;
  status?: VisualSectionStatus;
  /**
   * Whether the user may change the experiment: [Open the visual editor] on
   * a draft, the preview controls, which make a preview link, and the check
   * of which sites the server accepts show only then.
   */
  mayChange?: boolean;
}

/**
 * "Pages and changes" (#1545): a visual experiment's pages, and each
 * variant's page changes in words. Rendered only for an experiment whose
 * `visual_config` is not null; nothing for any other.
 *
 * The page changes are made in the visual editor, on the site's own page: on
 * a draft, a user who may change the experiment gets [Open the visual
 * editor]. Nothing here changes a page. Every value renders as text. While the
 * experiment is active, paused or completed it says its changes are fixed. A
 * stored value this page cannot read shows the error text rather than part of
 * the list. A variant's off-site links and images are warned about; a user
 * who may change the experiment gets each variant's preview controls and
 * whether the server accepts each site; and each site the pages are on offers
 * a website key.
 */
export function VisualPagesSection({ experiment, status = 'ready', mayChange = false }: VisualPagesSectionProps) {
  if (!isVisualExperiment(experiment)) return null;
  const pages = readPages(experiment);
  const rows = experiment.variants.map((variant) => ({ variant, changes: readChanges(variant) }));
  const unreadable = pages === null || rows.some((row) => row.changes === null);
  const shown: VisualSectionStatus = status === 'ready' && unreadable ? 'error' : status;

  return (
    <section
      aria-labelledby="visual-pages-heading"
      aria-busy={shown === 'loading' || undefined}
      className="mt-6 bg-white rounded-lg border border-slate-200 p-5"
      data-testid="visual-pages"
    >
      <h2 id="visual-pages-heading" className="text-base font-semibold text-slate-800">
        {VISUAL_SECTION_COPY.heading}
      </h2>
      {shown === 'loading' && (
        <p className="mt-2 text-sm text-slate-600" data-testid="visual-pages-loading">
          {VISUAL_SECTION_COPY.loading}
        </p>
      )}
      {shown === 'error' && (
        <p className="mt-2 text-sm text-red-700" data-testid="visual-pages-error">
          {VISUAL_SECTION_COPY.error}
        </p>
      )}
      {shown === 'ready' && pages !== null && (
        <>
          {pageChangesReadOnly(experiment.status) && (
            <p className="mt-2 text-sm text-slate-700" data-testid="visual-pages-read-only">
              {VISUAL_SECTION_COPY.readOnly}
            </p>
          )}
          {mayChange && experiment.status === 'draft' && <OpenVisualEditor experiment={experiment} />}
          <h3 className="mt-4 text-sm font-semibold text-slate-700">{VISUAL_SECTION_COPY.pagesHeading}</h3>
          <ul className="mt-1 list-disc pl-5 text-sm text-slate-700 break-words" data-testid="visual-pages-list">
            {pages.map((page, index) => (
              <li key={index} data-testid="visual-page">
                {describePage(page)}
              </li>
            ))}
          </ul>
          <h3 className="mt-4 text-sm font-semibold text-slate-700">{VISUAL_SECTION_COPY.changesHeading}</h3>
          <ul className="mt-1 divide-y divide-slate-100" data-testid="visual-variants">
            {rows.map(({ variant, changes }) => (
              <li key={variant.id} className="py-2 text-sm" data-testid="visual-variant">
                <p className="font-medium text-slate-800">{variant.name}</p>
                {variant.is_control ? (
                  <p className="text-slate-600" data-testid="visual-variant-control">
                    {VISUAL_SECTION_COPY.control}
                  </p>
                ) : changes === null || changes.length === 0 ? (
                  <p className="text-slate-600" data-testid="visual-variant-none">
                    {VISUAL_SECTION_COPY.noChanges}
                  </p>
                ) : (
                  <>
                    <ul className="mt-1 list-disc pl-5 text-slate-700 break-words" data-testid="visual-variant-changes">
                      {changes.map((change, index) => (
                        <li key={index} data-testid="visual-change">
                          {describeChange(change)}
                        </li>
                      ))}
                    </ul>
                    <OffSiteWarnings
                      variants={[{ name: variant.name, changes }]}
                      pages={pages}
                      editorUrl={readEditorUrl(experiment)}
                      className="mt-1 text-amber-900 break-words"
                    />
                  </>
                )}
                {mayChange && <VisualPreviewControls experimentId={experiment.id} variant={variant} />}
              </li>
            ))}
          </ul>
          {mayChange && <SiteOrigins editorUrl={readEditorUrl(experiment)} pages={pages} />}
          <WebsiteKeys hosts={pageHosts(pages)} />
        </>
      )}
    </section>
  );
}
