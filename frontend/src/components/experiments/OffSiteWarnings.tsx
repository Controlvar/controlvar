import React from 'react';
import type { VisualPage } from '@/types/experiments';
import { offSiteText, offSiteWarnings, siteHosts, WARNING_ICON_LABEL } from '@/utils/offSite';

interface OffSiteWarningsProps {
  /** The variants with their page changes; the control has none. */
  variants: { name: string; changes: unknown[] }[];
  pages: VisualPage[];
  editorUrl: string | null | undefined;
  className?: string;
}

/**
 * A visual experiment's off-site links and images (#1545), as warnings: text
 * with a named warning icon. Nothing is refused. The experiment page's change
 * list, the Start confirm and the visual editor's Start step show them.
 */
export function OffSiteWarnings({ variants, pages, editorUrl, className = '' }: OffSiteWarningsProps) {
  const warnings = offSiteWarnings(variants, siteHosts(pages, editorUrl));
  if (warnings.length === 0) return null;
  return (
    <ul className={`space-y-1 ${className}`} data-testid="off-site-warnings">
      {warnings.map((warning) => (
        <li key={`${warning.variant} ${warning.kind} ${warning.host}`} className="flex gap-1" data-testid="off-site-warning">
          <span role="img" aria-label={WARNING_ICON_LABEL}>
            ⚠
          </span>
          <span>{offSiteText(warning)}</span>
        </li>
      ))}
    </ul>
  );
}
