/**
 * Off-site links and images in a visual experiment's page changes (#1545):
 * the one place that decides where a change's address leads, used by the
 * experiment page's change list, the Start confirm and the visual editor's
 * Start step. Pure, with no imports beyond types.
 *
 * Hosts are compared as page rules compare them: lower case, without a port
 * or a user name, a bracketed address whole. An address is read the way a
 * browser reads it (the URL parser): `//host`, `https:\\host` and
 * `https://site@host/` all lead to `host`. A relative address stays on the
 * page's own site. The experiment's sites are the hosts of its pages and of
 * the page the editor opens.
 */
import type { VisualPage } from '@/types/experiments';

/** Two bases that differ only in their host: an address that resolves to different hosts against them is relative. */
const BASE_ONE = 'https://one.invalid/';
const BASE_TWO = 'https://two.invalid/';

function hostAgainst(address: string, base: string): string | null {
  try {
    return new URL(address, base).hostname.toLowerCase();
  } catch {
    return null;
  }
}

/** The host an address leads to; null when it is relative (on the page's own site) or names no host. */
export function addressHost(address: string): string | null {
  const one = hostAgainst(address, BASE_ONE);
  const two = hostAgainst(address, BASE_TWO);
  if (one === null || two === null || one !== two || one === '') return null;
  return one;
}

/** The experiment's sites: the hosts of its pages and of the page the editor opens, each once. */
export function siteHosts(pages: VisualPage[], editorUrl: string | null | undefined): string[] {
  const hosts: string[] = [];
  for (const url of [...pages.map((page) => page.url), editorUrl ?? '']) {
    const host = url ? addressHost(url) : null;
    if (host !== null && !hosts.includes(host)) hosts.push(host);
  }
  return hosts;
}

/** A change that sends visitors to, or shows them something from, a host that is not one of the experiment's sites. */
export interface OffSiteWarning {
  variant: string;
  kind: 'link' | 'image';
  host: string;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

/** Each variant's off-site links and images, each host once per variant and kind, in the order the changes list them. */
export function offSiteWarnings(variants: { name: string; changes: unknown[] }[], sites: string[]): OffSiteWarning[] {
  const found: OffSiteWarning[] = [];
  for (const variant of variants) {
    for (const change of variant.changes) {
      if (!isRecord(change)) continue;
      let kind: OffSiteWarning['kind'] | null = null;
      let address: unknown = null;
      if (change.op === 'set_attribute' && change.name === 'href') {
        kind = 'link';
        address = change.value;
      } else if (change.op === 'set_image') {
        kind = 'image';
        address = change.src;
      }
      if (kind === null || typeof address !== 'string') continue;
      const host = addressHost(address);
      if (host === null || sites.includes(host)) continue;
      if (!found.some((item) => item.variant === variant.name && item.kind === kind && item.host === host)) {
        found.push({ variant: variant.name, kind, host });
      }
    }
  }
  return found;
}

/** A warning's words. */
export function offSiteText(warning: OffSiteWarning): string {
  return warning.kind === 'link'
    ? `${warning.variant} links to ${warning.host}, which is not one of this experiment's sites. Check that you meant to send visitors there.`
    : `${warning.variant} shows an image from ${warning.host}, which is not one of this experiment's sites.`;
}

/** The warning icon's name, read by screen readers; the icon is never the only sign. */
export const WARNING_ICON_LABEL = 'Warning';
