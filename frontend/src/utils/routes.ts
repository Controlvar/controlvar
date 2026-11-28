/**
 * Routes rendered without the application shell. `/sso/complete` is one so
 * that it is never `protected`: RequireAuth would bounce an anonymous visitor
 * to `/login?next=`, carrying the SSO hand-off fragment along (C2b).
 * `/auth/callback`, where the Cognito Hosted UI returns a sign-in (#708), is
 * one for the same reason: its query holds the sign-in's code.
 */
const BARE_ROUTES = new Set<string>(['/login', '/', '/sso/complete', '/auth/callback']);

/**
 * Routes inside the shell that do not require a session. The API is still the
 * enforcement point; these pages are either static or call public endpoints
 * (the power calculator). `/privacy` is the public site's privacy notice;
 * `/books` and `/walkthroughs` are pages of the marketing build only
 * (`utils/marketing-only.ts`), listed so that, where they exist, they sit in
 * the shell with no session.
 */
const OPEN_ROUTE_PREFIXES = ['/docs', '/books', '/walkthroughs', '/power-calculator', '/privacy', '/404', '/500', '/_error'];

/**
 * Routes rendered with none of the dashboard's providers or shell: no session,
 * no sign-in redirect, no dashboard API client. Only the visual editor's
 * panel, which a customer's page shows inside its own; it talks to the API
 * through a client of its own. An exact path, never a prefix.
 */
const ISOLATED_ROUTES = new Set<string>(["/visual-editor/panel"]);

export type RouteKind = 'isolated' | 'bare' | 'open' | 'protected';

/**
 * Classify a Next.js route pattern (`router.pathname`, e.g. `/experiments/[id]`).
 */
export function routeKind(pathname: string): RouteKind {
  if (ISOLATED_ROUTES.has(pathname)) return 'isolated';
  if (BARE_ROUTES.has(pathname)) return 'bare';
  if (OPEN_ROUTE_PREFIXES.some((p) => pathname === p || pathname.startsWith(`${p}/`))) {
    return 'open';
  }
  return 'protected';
}
