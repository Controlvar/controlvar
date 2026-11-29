/**
 * `timeoutMs` covers the whole response, not only the headers: a server that sends a status and
 * its headers and then stalls must not hold a call, a render or a hook for longer than
 * `timeoutMs`. The fake bodies never arrive and ignore the abort, so each call settles only if the
 * SDK itself stops waiting while the body is read: planting any one body read untimed fails a test.
 */
import React from 'react';
import { renderHook, waitFor } from '@testing-library/react';
import { ExperimentationClient } from '../client/ExperimentationClient';
import { ServerClient } from '../client/ServerClient';
import { ExperimentationProvider } from '../context/ExperimentationProvider';
import { useFeatureFlag } from '../hooks/useFeatureFlag';
import { SdkConfig, UserContext } from '../client/types';

const config: SdkConfig = { apiKey: 'test-key', baseUrl: 'https://api.example.com', timeoutMs: 50 };
const user: UserContext = { userId: 'user-1' };
/** A call that outlives this was never stopped by `timeoutMs`. */
const GUARD_MS = 2_000;

/**
 * `global.fetch` answering with `status` and a body that never arrives. By default the body also
 * ignores the abort, so a call settles only if the SDK itself stops waiting; with `honourAbort` it
 * rejects when the request's signal aborts, as a real fetch body does.
 */
function stallBodies(status = 200, honourAbort = false): jest.Mock {
  const mock = jest.fn(async (_url: string, init?: RequestInit) => ({
    ok: status >= 200 && status < 300,
    status,
    json: () =>
      new Promise((_resolve, reject) => {
        if (!honourAbort) return;
        const abort = () => reject(new Error('The operation was aborted'));
        if (init?.signal?.aborted) abort();
        else init?.signal?.addEventListener('abort', abort, { once: true });
      }),
  }));
  global.fetch = mock as unknown as typeof fetch;
  return mock;
}

/** The promise's outcome, or 'PENDING' when it is still unsettled after the guard. */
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

describe('timeoutMs covers the body read', () => {
  test('ExperimentationClient rejects instead of waiting on the body', async () => {
    stallBodies();
    const client = new ExperimentationClient(config);
    const flag = await settled(client.evaluateFeatureFlagDetailed(user, 'flag').catch((e: Error) => e));
    expect(flag).toBeInstanceOf(Error);
    const assign = await settled(client.assignExperiment(user, 'exp').catch((e: Error) => e));
    expect(assign).toBeInstanceOf(Error);
  });

  test('ServerClient.evaluateFeatureFlag and assignExperiment settle to their defaults, with error set', async () => {
    stallBodies();
    const server = new ServerClient(config);
    const flag = await settled(server.evaluateFeatureFlag('flag', user));
    expect(flag).toMatchObject({ isEnabled: false, loading: false });
    expect((flag as { error?: Error }).error).toBeInstanceOf(Error);
    const assignment = await settled(server.assignExperiment('exp', user));
    expect(assignment).toMatchObject({ isControl: true, loading: false });
    expect((assignment as { error?: Error }).error).toBeInstanceOf(Error);
  });

  test('ServerClient.bootstrap settles with no answers', async () => {
    stallBodies();
    const server = new ServerClient(config);
    const result = await settled(server.bootstrap({ flags: ['flag'], experiments: ['exp'] }, user));
    expect(result).toEqual({ userId: 'user-1', flags: {}, experiments: {} });
  });

  test('a body that rejects when the request aborts ends the call too', async () => {
    stallBodies(200, true);
    const client = new ExperimentationClient(config);
    const flag = await settled(client.evaluateFeatureFlagDetailed(user, 'flag').catch((e: Error) => e));
    expect(flag).toBeInstanceOf(Error);
  });

  test('useFeatureFlag stops loading and sets error', async () => {
    stallBodies();
    const wrapper = ({ children }: { children: React.ReactNode }) => (
      <ExperimentationProvider config={config} user={user}>
        {children}
      </ExperimentationProvider>
    );
    const { result } = renderHook(() => useFeatureFlag('flag'), { wrapper });
    expect(result.current.loading).toBe(true);
    await waitFor(() => expect(result.current.loading).toBe(false), { timeout: GUARD_MS });
    expect(result.current.isEnabled).toBe(false);
    expect(result.current.error).toBeInstanceOf(Error);
  });

  describe('a request that finishes leaves no timer behind', () => {
    beforeEach(() => jest.useFakeTimers());
    afterEach(() => jest.useRealTimers());

    const answer = (status: number, body: unknown) => {
      global.fetch = jest.fn(async () => ({
        ok: status >= 200 && status < 300,
        status,
        json: async () => body,
      })) as unknown as typeof fetch;
    };
    const slow: SdkConfig = { ...config, timeoutMs: 60_000 };

    test('a body read in time', async () => {
      answer(200, { key: 'flag', enabled: true, config: null });
      const client = new ExperimentationClient(slow);
      await client.evaluateFeatureFlagDetailed(user, 'flag');
      expect(jest.getTimerCount()).toBe(0);
    });

    test('an error status', async () => {
      answer(500, { detail: 'boom' });
      const client = new ExperimentationClient(slow);
      await client.evaluateFeatureFlagDetailed(user, 'flag').catch(() => undefined);
      expect(jest.getTimerCount()).toBe(0);
    });

    test('a response whose body is never read (trackEvent)', async () => {
      answer(200, {});
      const client = new ExperimentationClient(slow);
      await client.trackEvent(user.userId, 'purchase', { experimentKey: 'exp' });
      expect(jest.getTimerCount()).toBe(0);
    });
  });
});
