/**
 * A visual experiment's site tag (#1545), as text: the install guide's tag
 * (sdk/visual/snippet.html) with this dashboard's addresses and a website key
 * put in. The dashboard serves the script at /controlvar-visual.js on its own
 * address. This module only writes the tag's text for a person to copy; the
 * dashboard never runs it.
 */

export interface SiteTagValues {
  /** This dashboard's address, `scheme://host[:port]`. */
  dashboardOrigin: string;
  /** The Controlvar API's address (`apiBase()`); '' when it is the dashboard's own. */
  apiUrl: string;
  /** The website key, shown once. */
  apiKey: string;
}

/** The tag a site puts first in the <head> of its pages. */
export function siteTag({ dashboardOrigin, apiUrl, apiKey }: SiteTagValues): string {
  const api = apiUrl === '' ? dashboardOrigin : apiUrl;
  return (
    `<script src="${dashboardOrigin}/controlvar-visual.js" data-api-url="${api}" ` +
    `data-api-key="${apiKey}" data-require-consent data-editor-origin="${dashboardOrigin}"></script>`
  );
}
