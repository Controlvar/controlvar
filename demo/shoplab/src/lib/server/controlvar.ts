/**
 * What ShopLab's server sends to Controlvar for the landing page test: the server's API
 * key and the names the test is created with. Imported only by src/proxy.ts and
 * src/pages/api/, which run on the server.
 *
 * The key is read from CONTROLVAR_SERVER_API_KEY, a name without the NEXT_PUBLIC_
 * prefix: Next.js puts only NEXT_PUBLIC_ settings into the bundle a browser loads, so
 * this one stays on the server. It is a production API key (the split URL routes take
 * no other). Unset or empty, /promo is served unsplit and a signup is not sent.
 */

/** The landing page test's experiment key. */
export const LANDING_EXPERIMENT_KEY = 'shoplab_landing_page';

/** The event the signup box sends, the test's primary metric. */
export const SIGNUP_EVENT = 'newsletter_signup';

/** The server's API key, or '' when it is not set. Read at each call, on the server. */
export function serverApiKey(): string {
  return process.env.CONTROLVAR_SERVER_API_KEY || '';
}
