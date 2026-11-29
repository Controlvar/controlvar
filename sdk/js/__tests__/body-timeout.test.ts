/**
 * `timeoutMs` covers the whole response, not only the headers: a server that sends a status and
 * its headers and then stalls must not hold a call for longer than `timeoutMs`. The fake bodies
 * below end only when the request's signal aborts, so each call settles only if the SDK's timer
 * is still running while the body is read.
 */
import { ExperimentationClient } from '../src/client';
import { RULESET_PATH } from '../src/local';
import type { ClientConfig, SwallowedOperation } from '../src/types';
import type { ExperimentationError } from '../src/errors';

const TIMEOUT_MS = 50;
/** A call that outlives this was never stopped by `timeoutMs`. */
const GUARD_MS = 2_000;

/** A response whose headers are in and whose body never arrives, until the request is aborted. */
function stalledBody(status: number, signal: AbortSignal | null | undefined) {
  return {
    ok: status >= 200 && status < 300,
    status,
    headers: { get: () => null },
    json: () =>
      new Promise((_resolve, reject) => {
        const abort = () => reject(new Error('The operation was aborted'));
        if (signal?.aborted) abort();
        else signal?.addEventListener('abort', abort, { once: true });
      }),
  };
}

/** `fetch` answering every request with `status` and a body that ends only on abort. */
function stalledFetch(status: number): jest.Mock {
  return jest.fn(async (_url: string, init: RequestInit) => stalledBody(status, init?.signal));
}

function config(fetchMock: jest.Mock, extra: Partial<ClientConfig> = {}): ClientConfig {
  return {
    apiUrl: 'https://api.example.com',
    apiKey: 'test-api-key',
    timeoutMs: TIMEOUT_MS,
    fetch: fetchMock as unknown as typeof fetch,
    ...extra,
  };
}

/** The promise's outcome, or the string 'PENDING' when it is still unsettled after the guard. */
async function settled<T>(promise: Promise<T>): Promise<T | 'PENDING'> {
  let timer: ReturnType<typeof setTimeout> | undefined;
  const guard = new Promise<'PENDING'>(resolve => {
    timer = setTimeout(() => resolve('PENDING'), GUARD_MS);
  });
  try {
    return await Promise.race([promise, guard]);
  } finally {
    clearTimeout(timer);
  }
}

const user = { userId: 'user-123' };

describe('timeoutMs covers the body read', () => {
  test('isFeatureEnabled and getVariant settle to their defaults', async () => {
    const client = new ExperimentationClient(config(stalledFetch(200), { defaultVariant: 'fallback' }));
    expect(await settled(client.isFeatureEnabled('flag', user))).toBe(false);
    expect(await settled(client.getVariant('exp', user))).toBe('fallback');
  });

  test('the typed value getters settle to the caller default and report TIMEOUT', async () => {
    const errors: Array<{ error: ExperimentationError; operation: SwallowedOperation }> = [];
    const client = new ExperimentationClient(
      config(stalledFetch(200), { onError: (error, operation) => errors.push({ error, operation }) })
    );
    expect(await settled(client.getStringValue('flag', user, 'dflt'))).toBe('dflt');
    expect(errors).toHaveLength(1);
    expect(errors[0].operation).toBe('value');
    expect(errors[0].error.code).toBe('TIMEOUT');
  });

  test('a call that throws rejects with TIMEOUT, not INVALID_RESPONSE', async () => {
    const client = new ExperimentationClient(config(stalledFetch(200)));
    const outcome = await settled(client.evaluateFlag('flag', user).catch((err: ExperimentationError) => err));
    expect(outcome).not.toBe('PENDING');
    expect((outcome as ExperimentationError).code).toBe('TIMEOUT');
    expect((outcome as ExperimentationError).message).toContain(`${TIMEOUT_MS} ms`);
  });

  test('an error status whose body stalls still rejects, with its status', async () => {
    const client = new ExperimentationClient(config(stalledFetch(503)));
    const outcome = await settled(client.evaluateFlag('flag', user).catch((err: ExperimentationError) => err));
    expect(outcome).not.toBe('PENDING');
    expect((outcome as ExperimentationError).code).toBe('HTTP_ERROR');
    expect((outcome as ExperimentationError).status).toBe(503);
  });

  test('a body reader that ignores the abort is still cut off', async () => {
    const fetchMock = jest.fn(async () => ({
      ok: true,
      status: 200,
      headers: { get: () => null },
      json: () => new Promise(() => undefined),
    }));
    const client = new ExperimentationClient(config(fetchMock));
    expect(await settled(client.isFeatureEnabled('flag', user))).toBe(false);
  });

  describe('a request that finishes leaves no timer behind', () => {
    beforeEach(() => jest.useFakeTimers());
    afterEach(() => jest.useRealTimers());

    const answer = (status: number, body: unknown) =>
      jest.fn(async () => ({
        ok: status >= 200 && status < 300,
        status,
        headers: { get: () => null },
        json: async () => body,
      }));

    test('a body read in time', async () => {
      const client = new ExperimentationClient(
        config(answer(200, { key: 'flag', enabled: true, config: null }), { timeoutMs: 60_000 })
      );
      expect(await client.isFeatureEnabled('flag', user)).toBe(true);
      expect(jest.getTimerCount()).toBe(0);
    });

    test('an error body read in time', async () => {
      const client = new ExperimentationClient(config(answer(500, { detail: 'boom' }), { timeoutMs: 60_000 }));
      expect(await client.isFeatureEnabled('flag', user)).toBe(false);
      expect(jest.getTimerCount()).toBe(0);
    });

    test('a response whose body is never read', async () => {
      const client = new ExperimentationClient(config(answer(201, {}), { timeoutMs: 60_000 }));
      expect(await client.reportError({ errorType: 'x', message: 'y' })).toBe(true);
      expect(jest.getTimerCount()).toBe(0);
    });
  });

  test('the local ruleset read settles: ready() reports the timeout, never hangs', async () => {
    const calls: string[] = [];
    const fetchMock = jest.fn(async (url: string, init: RequestInit) => {
      calls.push(url);
      return stalledBody(200, init?.signal);
    });
    const errors: Array<{ error: ExperimentationError; operation: SwallowedOperation }> = [];
    const client = new ExperimentationClient(
      config(fetchMock, { evaluation: 'local', onError: (error, operation) => errors.push({ error, operation }) })
    );
    try {
      const ready = await settled(client.ready());
      expect(ready).not.toBe('PENDING');
      expect(ready).toMatchObject({ ok: false });
      expect(calls.some(url => url.includes(RULESET_PATH))).toBe(true);
      expect(errors.some(e => e.operation === 'refresh' && e.error.code === 'TIMEOUT')).toBe(true);
    } finally {
      await client.close();
    }
  });
});
