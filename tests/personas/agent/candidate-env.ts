/**
 * The stack variables of the candidate gate, for candidates.config.ts: the
 * rule of tests/personas/agent/stack_env.py, in TypeScript. Both are tested
 * on the same cases (stack-env-cases.json), so they cannot drift apart.
 *
 * PLAYWRIGHT_API_URL, PLAYWRIGHT_BASE_URL, PLAYWRIGHT_PORT and POSTGRES_PORT
 * must all be set (there are no defaults); both URLs must be http(s) on a
 * loopback host, and so must POSTGRES_SERVER when it is set; POSTGRES_DB,
 * when set, must be letters, digits and underscores; the base URL's
 * port must be PLAYWRIGHT_PORT; no port may be a development port unless
 * GITHUB_ACTIONS is exactly "true" (a hosted runner); and DATABASE_URI and
 * SQLALCHEMY_DATABASE_URI, when set, must name POSTGRES_PORT on a loopback
 * host.
 *
 * No import: the config calls this before anything else it does.
 */

export const REQUIRED = [
  "PLAYWRIGHT_API_URL",
  "PLAYWRIGHT_BASE_URL",
  "PLAYWRIGHT_PORT",
  "POSTGRES_PORT",
] as const;

export const DEVELOPMENT_PORTS: ReadonlySet<number> = new Set([
  5432, 5433, 6379, 8000, 3000, 3001, 3100, 3200, 3300,
]);

const LOOPBACK: ReadonlySet<string> = new Set(["localhost", "127.0.0.1", "[::1]"]);
/** A database host is written without brackets. */
const DATABASE_LOOPBACK: ReadonlySet<string> = new Set(["localhost", "127.0.0.1", "[::1]", "::1"]);
const URL_SHAPE = /^(https?):\/\/(\[::1\]|[A-Za-z0-9.-]+)(?::([0-9]{1,5}))?(\/[^\s]*)?$/;
const PORT_SHAPE = /^[0-9]{1,5}$/;
/** Every URL to the database puts POSTGRES_DB in as it is, so a ? or / in it would change the URL. */
const DATABASE_NAME = /^[A-Za-z0-9_]{1,63}$/;
/** Read by the API and the seed before POSTGRES_*: when set, each must name POSTGRES_PORT on a loopback host. */
export const DATABASE_URLS = ["DATABASE_URI", "SQLALCHEMY_DATABASE_URI"] as const;
const DATABASE_URL_SHAPE =
  /^[A-Za-z][A-Za-z0-9+.-]{0,30}:\/\/(?:[^@/\s]{0,400}@)?(\[[0-9A-Fa-f:.]{1,60}\]|[^:/?#@\s[\]]{1,255})(?::([0-9]{1,5}))?(?:\/\S*)?$/;

type Env = Readonly<Record<string, string | undefined>>;

function port(name: string, value: string, hosted: boolean): { port?: number; reason?: string } {
  if (!PORT_SHAPE.test(value) || Number(value) < 1 || Number(value) > 65535) {
    return { reason: `${name} is not a port number` };
  }
  const number = Number(value);
  if (DEVELOPMENT_PORTS.has(number) && !hosted) {
    return { reason: `${name} port ${number} is a development port` };
  }
  return { port: number };
}

/** Why `env` may not start a candidate run, or null when it may. */
export function refusal(env: Env): string | null {
  for (const name of REQUIRED) {
    if (!env[name]) return `${name} is not set`;
  }
  const hosted = env.GITHUB_ACTIONS === "true";
  const ports: Record<string, number> = {};
  for (const name of ["PLAYWRIGHT_API_URL", "PLAYWRIGHT_BASE_URL"]) {
    const match = URL_SHAPE.exec(env[name] as string);
    if (!match) return `${name} is not an http(s) URL`;
    const [, scheme, host, given] = match;
    if (!LOOPBACK.has(host)) return `${name} host ${host} is not loopback`;
    const checked = port(name, given ?? (scheme === "https" ? "443" : "80"), hosted);
    if (checked.reason) return checked.reason;
    ports[name] = checked.port as number;
  }
  for (const name of ["PLAYWRIGHT_PORT", "POSTGRES_PORT"]) {
    const checked = port(name, env[name] as string, hosted);
    if (checked.reason) return checked.reason;
    ports[name] = checked.port as number;
  }
  const server = env.POSTGRES_SERVER;
  if (server && !DATABASE_LOOPBACK.has(server)) return `POSTGRES_SERVER host ${server} is not loopback`;
  const database = env.POSTGRES_DB;
  if (database && !DATABASE_NAME.test(database)) return "POSTGRES_DB is not a plain database name";
  for (const name of DATABASE_URLS) {
    const value = env[name];
    if (!value) continue;
    // A query (?host=, ?port=) can name another server than the host and port it follows.
    if (value.includes("?") || value.includes("#")) return `${name} has a query string`;
    const match = DATABASE_URL_SHAPE.exec(value);
    if (!match) return `${name} is not a database URL`;
    const host = match[1];
    const given = Number(match[2] ?? "5432");
    if (!DATABASE_LOOPBACK.has(host)) return `${name} host ${host} is not loopback`;
    if (given !== ports.POSTGRES_PORT) return `${name} port ${given} is not POSTGRES_PORT ${ports.POSTGRES_PORT}`;
  }
  if (ports.PLAYWRIGHT_BASE_URL !== ports.PLAYWRIGHT_PORT) {
    return `PLAYWRIGHT_BASE_URL port ${ports.PLAYWRIGHT_BASE_URL} is not PLAYWRIGHT_PORT ${ports.PLAYWRIGHT_PORT}`;
  }
  return null;
}
