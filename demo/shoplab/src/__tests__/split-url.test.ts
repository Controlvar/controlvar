/**
 * @jest-environment node
 */
/**
 * The landing page's split URL test on ShopLab's server: src/lib/server/splitUrl.ts
 * decides each request by the rules of docs/api/split-url.md, and src/proxy.ts applies
 * the answer. A fake API, a fake clock and made-up ids: no server, no wall clock.
 */
import { NextRequest } from 'next/server';
import { parseRelativeURL } from 'next/dist/shared/lib/router/utils/relativize-url';
import {
  ASSIGN_PATH,
  COOKIE_NAME,
  HttpFailure,
  ROUTES_PATH,
  SplitUrl,
  createSplitter,
  visitorCookie,
  type Http,
  type HttpAnswer,
  type SplitAnswer,
  type SplitRequest,
} from '@/lib/server/splitUrl';

const API = 'http://127.0.0.1:9';
const SERVER_KEY = 'server-key-sentinel';
const EXPERIMENT = 'shoplab_landing_page';
const OWN = 'http://localhost:3200';
const ROUTES = {
  routes: [{ experiment_key: EXPERIMENT, experiment_id: 'exp-1', host: 'localhost', path: '/promo' }],
  max_age: 60,
};

type Reply = HttpAnswer | HttpFailure;

function ok(json: unknown): HttpAnswer {
  return { status: 200, body: JSON.stringify(json) };
}

function redirect(location: unknown) {
  return { experiment_key: EXPERIMENT, user_id: 'u', action: 'redirect', location, variant_id: 'v2', variant_name: 'redesign', assigned: true, reason: 'assigned' };
}

function serve(reason = 'assigned') {
  return { experiment_key: EXPERIMENT, user_id: 'u', action: 'serve', location: null, variant_id: 'v1', variant_name: 'control', assigned: reason === 'assigned', reason };
}

interface Call {
  method: string;
  url: string;
  headers: Record<string, string>;
  body: Record<string, unknown> | null;
}

class FakeApi {
  calls: Call[] = [];
  routesReply: Reply = ok(ROUTES);
  assignReply: (payload: Record<string, unknown>) => Reply = () => ok(serve());

  http: Http = async (method, url, headers, body) => {
    const payload = body === null ? null : (JSON.parse(body) as Record<string, unknown>);
    this.calls.push({ method, url, headers, body: payload });
    const reply = url === API + ROUTES_PATH ? this.routesReply : this.assignReply(payload ?? {});
    if (reply instanceof HttpFailure) throw reply;
    return reply;
  };

  assigns(): Call[] {
    return this.calls.filter((c) => c.url === API + ASSIGN_PATH);
  }

  routeFetches(): Call[] {
    return this.calls.filter((c) => c.url === API + ROUTES_PATH);
  }
}

function setup() {
  const api = new FakeApi();
  const clock = { now: 1000 };
  const log: string[] = [];
  let made = 0;
  const split = new SplitUrl({
    apiUrl: API,
    apiKey: SERVER_KEY,
    http: api.http,
    clock: () => clock.now,
    newId: () => `made-up-${(made += 1)}`,
    log: (line) => log.push(line),
  });
  return { api, clock, log, split };
}

function request(over: Partial<SplitRequest> = {}): SplitRequest {
  return {
    method: 'GET',
    protocol: 'http:',
    host: 'localhost:3200',
    path: '/promo',
    query: '',
    cookie: `${COOKIE_NAME}=visitor-1`,
    userAgent: 'Mozilla/5.0',
    prefetch: false,
    dataRequest: false,
    ...over,
  };
}

function header(answer: SplitAnswer, name: string): string[] {
  return answer.headers.filter(([n]) => n.toLowerCase() === name.toLowerCase()).map(([, v]) => v);
}

describe('the split URL rules', () => {
  it('sends a visitor the API puts in the redesign to /promo-b with a 302, no-store and the visitor-id cookie', async () => {
    const { api, split } = setup();
    api.assignReply = () => ok(redirect(`${OWN}/promo-b`));
    const answer = await split.answer(request({ cookie: '' }));
    expect(answer.status).toBe(302);
    expect(answer.outcome).toBe('redirected');
    expect(answer.headers).toEqual([
      ['Location', `${OWN}/promo-b`],
      ['Cache-Control', 'no-store'],
      ['Set-Cookie', `${COOKIE_NAME}=made-up-1; Max-Age=2592000; Path=/; SameSite=Lax; Secure`],
      ['X-Split-URL', 'redirected'],
    ]);
    expect(api.assigns()[0].body).toMatchObject({ experiment_key: EXPERIMENT, user_id: 'made-up-1' });
  });

  it('serves a visitor in the control the page with Cache-Control private and served', async () => {
    const { split } = setup();
    const answer = await split.answer(request());
    expect(answer).toEqual({ outcome: 'served', status: null, headers: [['X-Split-URL', 'served']], entry: true });
  });

  it.each(['holdout', 'mutual_exclusion', 'targeting', 'coverage', 'not_entry'])('serves a visitor the API answers %s as not-enrolled', async (reason) => {
    const { api, split } = setup();
    api.assignReply = () => ok(serve(reason));
    const answer = await split.answer(request());
    expect(answer.outcome).toBe('not-enrolled');
    expect(header(answer, 'X-Split-URL')).toEqual(['not-enrolled']);
    expect(answer.entry).toBe(true);
  });

  it('does not follow a location on another origin', async () => {
    for (const location of ['http://other.example/promo-b', 'http://localhost:3201/promo-b', 'https://localhost:3200/promo-b', 'ftp://localhost:3200/promo-b']) {
      const { api, log, split } = setup();
      api.assignReply = () => ok(redirect(location));
      const answer = await split.answer(request());
      expect(answer.status).toBeNull();
      expect(answer.outcome).toBe('failed');
      expect(header(answer, 'Location')).toEqual([]);
      expect(log).toEqual(['split_url_failed status=cross-origin']);
      // It refuses only that request: the next visitor is asked about.
      await split.answer(request());
      expect(api.assigns()).toHaveLength(2);
    }
  });

  it('follows a location only when the redirect path begins with a single slash', async () => {
    for (const location of [`${OWN}//example.invalid/`, `${OWN}/\\example.invalid/a`, `${OWN}//example.invalid`]) {
      const { api, log, split } = setup();
      api.assignReply = () => ok(redirect(location));
      const answer = await split.answer(request());
      expect(answer.outcome).toBe('failed');
      expect(header(answer, 'Location')).toEqual([]);
      expect(log).toEqual(['split_url_failed status=cross-origin']);
    }
  });

  it('does not follow a location with a line break', async () => {
    for (const location of [`${OWN}/promo-b\r\nSet-Cookie: a=b`, `${OWN}/promo-b\nX: y`, `${OWN}/promo-b\r`, null, 42, 'not a url']) {
      const { api, log, split } = setup();
      api.assignReply = () => ok(redirect(location));
      const answer = await split.answer(request());
      expect(answer.outcome).toBe('failed');
      expect(header(answer, 'Location')).toEqual([]);
      expect(log).toEqual(['split_url_failed status=unparseable']);
      await split.answer(request());
      expect(api.assigns()).toHaveLength(2);
    }
  });

  it("builds the Location from the request's own origin", async () => {
    const cases: Array<[Partial<SplitRequest>, string, string]> = [
      [{}, 'http://LOCALHOST:3200/promo-b?utm_source=mail', `${OWN}/promo-b?utm_source=mail`],
      [{}, `${OWN}/promo-b#top`, `${OWN}/promo-b`],
      [{ host: 'LocalHost:3200' }, `${OWN}/promo-b`, `${OWN}/promo-b`],
      [{ host: 'localhost:80' }, 'http://localhost/promo-b', 'http://localhost/promo-b'],
      [{ host: 'localhost', protocol: 'https:' }, 'https://localhost:443/promo-b', 'https://localhost/promo-b'],
    ];
    for (const [over, location, expected] of cases) {
      const { api, split } = setup();
      api.assignReply = () => ok(redirect(location));
      const answer = await split.answer(request(over));
      expect(header(answer, 'Location')).toEqual([expected]);
    }
  });

  it('answers failed and asks nothing when the Host header is not a host and port', async () => {
    for (const host of ['localhost:3200@other.example', 'localhost:3200/extra', 'localhost:3200?x=1', 'localhost:3200#x']) {
      const { api, log, split } = setup();
      api.assignReply = () => ok(redirect(`${OWN}/promo-b`));
      const answer = await split.answer(request({ host, cookie: '' }));
      expect(answer.outcome).toBe('failed');
      expect(header(answer, 'Location')).toEqual([]);
      expect(header(answer, 'Set-Cookie')).toEqual([visitorCookie('made-up-1')]);
      expect(api.assigns()).toHaveLength(0);
      expect(log).toEqual(['split_url_failed status=cross-origin']);
      // It refuses only that request: the next visitor is asked about.
      expect((await split.answer(request())).outcome).toBe('redirected');
    }
    for (const host of ['localhost:3200', 'LOCALHOST:3200', 'localhost:80']) {
      const { api, split } = setup();
      await split.answer(request({ host }));
      expect(api.assigns()).toHaveLength(1);
    }
  });

  it("keeps every Location it sends on the own origin when Next.js makes it relative", async () => {
    // Next.js answers a proxy's redirect to its own origin with a relative Location
    // (parseRelativeURL); a browser resolves that against the page it asked for.
    const page = `${OWN}/promo`;
    const accepted = [`${OWN}/promo-b`, `${OWN}/promo-b?a=1&b=2`, 'http://LOCALHOST:3200/promo-b/', `${OWN}/promo-b/%2F%2Fx`];
    for (const location of accepted) {
      const { api, split } = setup();
      api.assignReply = () => ok(redirect(location));
      const [sent] = header(await split.answer(request()), 'Location');
      const relative = parseRelativeURL(sent, page);
      expect(relative.isRelative).toBe(true);
      expect(new URL(relative.url, page).origin).toBe(OWN);
    }
    // The control: had a path beginning with two slashes been sent, Next.js would have
    // made it a location on another host.
    const escaped = parseRelativeURL(`${OWN}//example.invalid/`, page);
    expect(escaped.url).toBe('//example.invalid/');
    expect(new URL(escaped.url, page).origin).not.toBe(OWN);
  });

  it('asks nothing for a HEAD, another method or a prefetch', async () => {
    const cases: Array<[Partial<SplitRequest>, boolean]> = [
      [{ method: 'HEAD' }, false],
      [{ method: 'POST' }, false],
      [{ method: 'OPTIONS' }, false],
      [{ prefetch: true }, true],
      [{ prefetch: true, cookie: '' }, true],
    ];
    for (const [over, entry] of cases) {
      const { api, split } = setup();
      const answer = await split.answer(request(over));
      expect(answer).toEqual({ outcome: 'skipped', status: null, headers: [['X-Split-URL', 'skipped']], entry });
      expect(api.assigns()).toHaveLength(0);
    }
  });

  it('answers a Next.js data request skipped and asks nothing', async () => {
    const { api, split } = setup();
    const answer = await split.answer(request({ dataRequest: true, cookie: '' }));
    expect(answer.outcome).toBe('skipped');
    expect(header(answer, 'Set-Cookie')).toEqual([]);
    expect(api.assigns()).toHaveLength(0);
  });

  it('makes up an id for a visitor without the cookie and sets it on every answer', async () => {
    const replies: Reply[] = [
      ok(redirect(`${OWN}/promo-b`)),
      ok(serve()),
      ok(serve('holdout')),
      { status: 500, body: '' },
      ok(redirect('http://other.example/x')),
    ];
    for (const reply of replies) {
      const { api, split } = setup();
      api.assignReply = () => reply;
      const answer = await split.answer(request({ cookie: 'other=1' }));
      expect(header(answer, 'Set-Cookie')).toEqual([visitorCookie('made-up-1')]);
      expect(api.assigns()[0].body?.user_id).toBe('made-up-1');
    }
    const { api, split } = setup();
    const answer = await split.answer(request({ cookie: `a=1; ${COOKIE_NAME}=visitor-9; ${COOKIE_NAME}=visitor-10` }));
    expect(header(answer, 'Set-Cookie')).toEqual([]);
    expect(api.assigns()[0].body?.user_id).toBe('visitor-9');
  });

  it('serves a visitor whose cookie is unusable as it is, asking nothing', async () => {
    for (const value of ['', 'x'.repeat(256), 'a\u0001b', 'a\u007fb']) {
      const { api, split } = setup();
      const answer = await split.answer(request({ cookie: `${COOKIE_NAME}=${value}` }));
      expect(answer.outcome).toBe('skipped');
      expect(header(answer, 'Set-Cookie')).toEqual([]);
      expect(api.assigns()).toHaveLength(0);
    }
    const { api, split } = setup();
    await split.answer(request({ cookie: `${COOKIE_NAME}=${'x'.repeat(255)}` }));
    expect(api.assigns()).toHaveLength(1);
  });

  it('serves a request on another host or path as it is', async () => {
    for (const over of [{ host: '127.0.0.1:3200' }, { path: '/promo-b' }, { path: '/Promo' }]) {
      const { api, split } = setup();
      const answer = await split.answer(request(over));
      expect(answer).toEqual({ outcome: 'not-routed', status: null, headers: [], entry: false });
      expect(api.assigns()).toHaveLength(0);
    }
  });

  it("sends the entry's host, the path as sent, and the key only in X-API-Key", async () => {
    const { api, split } = setup();
    await split.answer(request({ host: 'LocalHost:3200', path: '/promo/' }));
    const [routes] = api.routeFetches();
    expect(routes.method).toBe('GET');
    const [assign] = api.assigns();
    expect(assign.method).toBe('POST');
    expect(assign.body).toEqual({
      experiment_key: EXPERIMENT,
      user_id: 'visitor-1',
      host: 'localhost',
      path: '/promo/',
      query: null,
      user_agent: 'Mozilla/5.0',
    });
    for (const call of api.calls) {
      expect(call.headers['X-API-Key']).toBe(SERVER_KEY);
      expect(JSON.stringify(call.body)).not.toContain(SERVER_KEY);
      expect(call.url).not.toContain(SERVER_KEY);
    }
  });

  it('sends the query and the User-Agent only when the API accepts them', async () => {
    const cases: Array<[Partial<SplitRequest>, unknown, unknown]> = [
      [{ query: 'utm_source=mail' }, 'utm_source=mail', 'Mozilla/5.0'],
      [{ query: 'a=1#b' }, null, 'Mozilla/5.0'],
      [{ query: 'a=1 b' }, null, 'Mozilla/5.0'],
      [{ query: 'a=\u0001' }, null, 'Mozilla/5.0'],
      [{ query: 'q'.repeat(8192) }, 'q'.repeat(8192), 'Mozilla/5.0'],
      [{ query: 'q'.repeat(8193) }, null, 'Mozilla/5.0'],
      [{ userAgent: 'u'.repeat(2000) }, null, 'u'.repeat(1024)],
      [{ userAgent: 'a\u0000b' }, null, null],
      [{ userAgent: null }, null, null],
    ];
    for (const [over, query, userAgent] of cases) {
      const { api, split } = setup();
      const answer = await split.answer(request(over));
      expect(answer.outcome).toBe('served');
      expect(api.assigns()[0].body).toMatchObject({ query, user_agent: userAgent });
    }
  });
});

describe('the routes table and the 30 s skip', () => {
  it('keeps the routes table for its max_age, clamped to 10-300 seconds', async () => {
    for (const [maxAge, kept] of [
      [60, 60],
      [1, 10],
      [10_000, 300],
    ]) {
      const { api, clock, split } = setup();
      api.routesReply = ok({ ...ROUTES, max_age: maxAge });
      await split.answer(request());
      clock.now += kept - 1;
      await split.answer(request());
      expect(api.routeFetches()).toHaveLength(1);
      clock.now += 1;
      await split.answer(request());
      expect(api.routeFetches()).toHaveLength(2);
    }
  });

  it('keeps the last routes table when a fetch fails', async () => {
    const { api, clock, log, split } = setup();
    await split.answer(request());
    clock.now += 60;
    api.routesReply = { status: 503, body: '' };
    const answer = await split.answer(request());
    // The entry is still known; the failure stops the asking for 30 s.
    expect(answer.outcome).toBe('failed');
    expect(log).toEqual(['split_url_failed status=503']);
    clock.now += 30;
    api.routesReply = ok(ROUTES);
    expect((await split.answer(request())).outcome).toBe('served');
  });

  it('fetches the routes at most once in 30 seconds after a failed fetch', async () => {
    for (const reply of [{ status: 404, body: '' }, { status: 401, body: '' }, new HttpFailure('timeout'), { status: 200, body: 'not json' }]) {
      const { api, clock, split } = setup();
      api.routesReply = reply;
      for (let second = 0; second < 30; second += 1) {
        const answer = await split.answer(request());
        expect(answer.outcome).toBe('not-routed');
        clock.now += 1;
      }
      expect(api.routeFetches()).toHaveLength(1);
      await split.answer(request());
      expect(api.routeFetches()).toHaveLength(2);
      expect(api.assigns()).toHaveLength(0);
    }
  });

  it('stops asking for 30 seconds after a failed assign', async () => {
    const failures: Array<[Reply, string]> = [
      [{ status: 503, body: '' }, '503'],
      [{ status: 401, body: '' }, '401'],
      [{ status: 403, body: '' }, '403'],
      [{ status: 429, body: '' }, '429'],
      [new HttpFailure('timeout'), 'timeout'],
      [new HttpFailure('unreachable'), 'unreachable'],
      [{ status: 200, body: '<html>' }, 'unparseable'],
      [ok({ action: 'serve' }), 'unparseable'],
    ];
    for (const [reply, status] of failures) {
      const { api, clock, log, split } = setup();
      api.assignReply = () => reply;
      expect((await split.answer(request())).outcome).toBe('failed');
      expect(log).toEqual([`split_url_failed status=${status}`]);
      api.assignReply = () => ok(serve());
      clock.now += 29;
      const skipped = await split.answer(request({ cookie: '' }));
      expect(skipped.outcome).toBe('failed');
      expect(header(skipped, 'Set-Cookie')).toHaveLength(1);
      expect(api.assigns()).toHaveLength(1);
      clock.now += 1;
      expect((await split.answer(request())).outcome).toBe('served');
      expect(api.assigns()).toHaveLength(2);
    }
  });

  it('refuses only that request on a 4xx other than 401, 403 and 429', async () => {
    for (const status of [400, 404, 409, 422]) {
      const { api, log, split } = setup();
      api.assignReply = () => ({ status, body: '{}' });
      expect((await split.answer(request())).outcome).toBe('failed');
      api.assignReply = () => ok(serve());
      expect((await split.answer(request())).outcome).toBe('served');
      expect(log).toEqual([`split_url_failed status=${status}`]);
    }
  });
});

describe('without the server key', () => {
  it('asks nothing without the server key, serves the page failed and says so once', async () => {
    const log: string[] = [];
    const api = new FakeApi();
    const split = createSplitter({ apiUrl: API, apiKey: '', http: api.http, clock: () => 0, newId: () => 'x', log: (l) => log.push(l) });
    for (const over of [{}, { cookie: '' }, { method: 'HEAD' }]) {
      expect(await split.answer(request(over))).toEqual({
        outcome: 'failed',
        status: null,
        headers: [['X-Split-URL', 'failed']],
        entry: false,
      });
    }
    expect(api.calls).toEqual([]);
    expect(log).toEqual(['split_url_failed status=no-key']);
  });
});

describe('the log', () => {
  it('never writes the key, a visitor id or a location in a log line', async () => {
    const lines: string[] = [];
    const replies: Reply[] = [
      ok(redirect('http://other.example/secret-path')),
      ok(redirect(`${OWN}//example.invalid/secret-path`)),
      ok(redirect(`${OWN}/x\r\nsecret-path`)),
      { status: 400, body: JSON.stringify({ detail: 'visitor-7 secret-path' }) },
      { status: 500, body: SERVER_KEY },
      new HttpFailure('timeout'),
      { status: 200, body: 'secret-path' },
    ];
    for (const reply of replies) {
      const { api, log, split } = setup();
      api.assignReply = () => reply;
      await split.answer(request({ cookie: `${COOKIE_NAME}=visitor-7` }));
      await split.answer(request({ cookie: '' }));
      lines.push(...log);
    }
    const { api, log, split } = setup();
    api.routesReply = { status: 500, body: SERVER_KEY };
    await split.answer(request());
    lines.push(...log);
    expect(lines.length).toBeGreaterThanOrEqual(replies.length + 1);
    for (const line of lines) {
      expect(line).toMatch(/^split_url_failed status=[a-z0-9-]+$/);
      for (const secret of [SERVER_KEY, 'visitor-7', 'made-up-1', 'secret-path', 'example']) {
        expect(line).not.toContain(secret);
      }
    }
  });
});

describe('the proxy', () => {
  const saved = { ...process.env };
  let fetchMock: jest.Mock;

  function load(key: string | undefined): typeof import('@/proxy') {
    delete process.env.CONTROLVAR_SERVER_API_KEY;
    if (key !== undefined) process.env.CONTROLVAR_SERVER_API_KEY = key;
    process.env.NEXT_PUBLIC_CONTROLVAR_API_URL = API;
    let mod: typeof import('@/proxy') | undefined;
    jest.isolateModules(() => {
      mod = require('@/proxy');
    });
    return mod as typeof import('@/proxy');
  }

  function apiAnswers(assign: unknown) {
    fetchMock = jest.fn(async (url: string) => {
      const body = url === API + ROUTES_PATH ? ROUTES : assign;
      return new Response(JSON.stringify(body), { status: 200 });
    });
    global.fetch = fetchMock as unknown as typeof fetch;
  }

  function promo(headers: Record<string, string> = {}, method = 'GET'): NextRequest {
    return new NextRequest(`${OWN}/promo`, { method, headers: { host: 'localhost:3200', ...headers } });
  }

  beforeEach(() => {
    jest.spyOn(console, 'warn').mockImplementation(() => undefined);
  });

  afterEach(() => {
    process.env = { ...saved };
    jest.restoreAllMocks();
  });

  it('splits /promo only', () => {
    apiAnswers(serve());
    expect(load(SERVER_KEY).config).toEqual({ matcher: ['/promo'] });
  });

  it('answers a redirect with the decided headers', async () => {
    apiAnswers(redirect(`${OWN}/promo-b?utm_source=mail`));
    const response = await load(SERVER_KEY).proxy(promo({}));
    expect(response.status).toBe(302);
    expect(response.headers.get('location')).toBe(`${OWN}/promo-b?utm_source=mail`);
    expect(response.headers.get('cache-control')).toBe('no-store');
    expect(response.headers.get('x-split-url')).toBe('redirected');
    expect(response.headers.get('set-cookie')).toMatch(/^controlvar_uid=[0-9a-f-]{36}; Max-Age=2592000; Path=\/; SameSite=Lax; Secure$/);
    const [, init] = fetchMock.mock.calls[1];
    expect(init.headers['X-API-Key']).toBe(SERVER_KEY);
  });

  it('serves a visitor in the control with Cache-Control private', async () => {
    apiAnswers(serve());
    const response = await load(SERVER_KEY).proxy(promo({ cookie: `${COOKIE_NAME}=visitor-1` }));
    expect(response.status).toBe(200);
    expect(response.headers.get('x-middleware-next')).toBe('1');
    expect(response.headers.get('cache-control')).toBe('private');
    expect(response.headers.get('x-split-url')).toBe('served');
    expect(response.headers.get('set-cookie')).toBeNull();
  });

  it('passes a data request, a prefetch and a HEAD through skipped', async () => {
    apiAnswers(redirect(`${OWN}/promo-b`));
    const { proxy } = load(SERVER_KEY);
    for (const request of [promo({ 'x-nextjs-data': '1' }), promo({ 'sec-purpose': 'prefetch;prerender' }), promo({ purpose: 'prefetch' }), promo({}, 'HEAD')]) {
      const response = await proxy(request);
      expect(response.status).toBe(200);
      expect(response.headers.get('x-split-url')).toBe('skipped');
      expect(response.headers.get('location')).toBeNull();
    }
    expect(fetchMock.mock.calls.map(([url]) => url)).toEqual([API + ROUTES_PATH]);
  });

  it('serves /promo unsplit without the server key', async () => {
    apiAnswers(redirect(`${OWN}/promo-b`));
    const response = await load('').proxy(promo({}));
    expect(response.status).toBe(200);
    expect(response.headers.get('x-split-url')).toBe('failed');
    expect(response.headers.get('location')).toBeNull();
    expect(fetchMock).not.toHaveBeenCalled();
    expect(console.warn).toHaveBeenCalledWith('split_url_failed status=no-key');
  });
});
