/**
 * `recordDecision` (#2598, beta): one POST to the route PR-2 added, with the
 * body as the API takes it, and the note counted the way the API counts it.
 */
import { DECISION_NOTE_MAX, noteLength, recordDecision } from '@/services/experimentDecision';

const mockFetch = jest.fn();
global.fetch = mockFetch;

const BASE = 'http://localhost:8000';

beforeEach(() => {
  mockFetch.mockReset();
  localStorage.clear();
  process.env.NEXT_PUBLIC_API_URL = BASE;
});

afterAll(() => {
  delete process.env.NEXT_PUBLIC_API_URL;
});

describe('recordDecision', () => {
  it('POSTs the body as JSON to /api/v1/experiments/{id}/decision and answers the record', async () => {
    const answer = { choice: 'ship', variant_id: 'v2', verdict: 'CONTINUE_TESTING' };
    mockFetch.mockResolvedValueOnce({ ok: true, json: () => Promise.resolve(answer) } as Response);
    const body = { choice: 'ship' as const, variant_id: 'v2', note: 'Why' };
    await expect(recordDecision('exp-1', body)).resolves.toEqual(answer);
    expect(mockFetch).toHaveBeenCalledTimes(1);
    const [url, init] = mockFetch.mock.calls[0];
    expect(url).toBe(`${BASE}/api/v1/experiments/exp-1/decision`);
    expect(init).toEqual(
      expect.objectContaining({
        method: 'POST',
        headers: expect.objectContaining({ 'Content-Type': 'application/json' }),
        body: JSON.stringify(body),
      }),
    );
  });
});

describe('noteLength', () => {
  it('counts code points, as the API (Python) does, not UTF-16 units', () => {
    expect(DECISION_NOTE_MAX).toBe(1000);
    expect(noteLength('')).toBe(0);
    expect(noteLength('abc')).toBe(3);
    // One emoji: two UTF-16 units, one character to the API.
    expect('😀'.length).toBe(2);
    expect(noteLength('😀')).toBe(1);
    expect(noteLength('é\n😀a')).toBe(4);
  });
});
