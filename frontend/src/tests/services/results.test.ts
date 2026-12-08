import { ResultsService } from '@/services/results';
import { ApiError, TOKEN_STORAGE_KEY } from '@/services/api';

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

function mockOk(data: unknown) {
  mockFetch.mockResolvedValueOnce({
    ok: true,
    json: () => Promise.resolve(data),
  } as Response);
}

function mockError(status = 500, statusText = 'Internal Server Error') {
  mockFetch.mockResolvedValueOnce({
    ok: false,
    status,
    statusText,
  } as Response);
}

describe('ResultsService.getResults', () => {
  it('calls the correct URL', async () => {
    mockOk({ experiment_id: 'abc' });
    await ResultsService.getResults('abc');
    expect(mockFetch).toHaveBeenCalledWith(`${BASE}/api/v1/results/abc`, expect.any(Object));
  });

  // GET /results/{id} reads no metric_id; the client no longer sends one (#664).
  it('sends no metric_id', async () => {
    mockOk({});
    await ResultsService.getResults('abc', { breakdown: 'country' });
    const url = mockFetch.mock.calls[0][0] as string;
    expect(url).not.toContain('metric_id');
  });

  it('appends breakdown param when provided', async () => {
    mockOk({});
    await ResultsService.getResults('abc', { breakdown: 'country' });
    const url = mockFetch.mock.calls[0][0] as string;
    expect(url).toContain('breakdown=country');
  });

  it('returns parsed JSON on success', async () => {
    const payload = { experiment_id: 'abc', experiment_name: 'Test' };
    mockOk(payload);
    const result = await ResultsService.getResults('abc');
    expect(result).toEqual(payload);
  });

  it('sends the bearer token when one is stored', async () => {
    localStorage.setItem(TOKEN_STORAGE_KEY, 'tok');
    mockOk({});
    await ResultsService.getResults('abc');
    const init = mockFetch.mock.calls[0][1] as RequestInit;
    expect((init.headers as Record<string, string>).Authorization).toBe('Bearer tok');
  });

  it('throws ApiError on non-ok response', async () => {
    mockError(404, 'Not Found');
    const err = await ResultsService.getResults('abc').catch((e) => e);
    expect(err).toBeInstanceOf(ApiError);
    expect(err.status).toBe(404);
    expect(err.message).toBe('Not Found');
  });
});

// A9 (#580): the dashboard's stored settings reach the URL exactly. buildQuery
// drops undefined, so a field the service forgot would vanish silently.
describe('ResultsService.getResults analysis settings', () => {
  it('sends the correction method and confidence level it is given', async () => {
    mockOk({});
    await ResultsService.getResults('abc', {
      correction_method: 'benjamini_hochberg',
      confidence_level: 0.9,
    });
    const url = new URL(mockFetch.mock.calls[0][0] as string);
    expect(url.pathname).toBe('/api/v1/results/abc');
    expect(url.searchParams.get('correction_method')).toBe('benjamini_hochberg');
    expect(url.searchParams.get('confidence_level')).toBe('0.9');
  });

  it('sends them beside a breakdown', async () => {
    mockOk({});
    await ResultsService.getResults('abc', {
      breakdown: 'country',
      correction_method: 'none',
      confidence_level: 0.92,
    });
    const url = new URL(mockFetch.mock.calls[0][0] as string);
    expect(url.searchParams.get('breakdown')).toBe('country');
    expect(url.searchParams.get('correction_method')).toBe('none');
    expect(url.searchParams.get('confidence_level')).toBe('0.92');
  });

  it('sends neither when none is given, so the server uses the stored ones', async () => {
    mockOk({});
    await ResultsService.getResults('abc');
    const url = new URL(mockFetch.mock.calls[0][0] as string);
    expect(url.searchParams.has('correction_method')).toBe(false);
    expect(url.searchParams.has('confidence_level')).toBe(false);
  });
});

// Refresh results: `fresh` asks the API to compute now; nothing else sends use_cache.
describe('ResultsService.getResults fresh', () => {
  it('sends use_cache=false with fresh, beside the settings and a breakdown', async () => {
    mockOk({});
    await ResultsService.getResults(
      'abc',
      { breakdown: 'country', correction_method: 'none', confidence_level: 0.92 },
      { fresh: true },
    );
    const url = new URL(mockFetch.mock.calls[0][0] as string);
    expect(url.searchParams.get('use_cache')).toBe('false');
    expect(url.searchParams.get('breakdown')).toBe('country');
    expect(url.searchParams.get('correction_method')).toBe('none');
    expect(url.searchParams.get('confidence_level')).toBe('0.92');
  });

  it.each([
    ['no options', undefined],
    ['fresh: false', { fresh: false }],
  ])('sends no use_cache with %s', async (_label, options) => {
    mockOk({});
    await ResultsService.getResults('abc', { breakdown: 'country' }, options);
    const url = new URL(mockFetch.mock.calls[0][0] as string);
    expect(url.searchParams.has('use_cache')).toBe(false);
  });
});

describe('ResultsService.getDailyResults', () => {
  it('calls the correct URL', async () => {
    mockOk({ experiment_id: 'abc', series: [] });
    await ResultsService.getDailyResults('abc');
    expect(mockFetch).toHaveBeenCalledWith(`${BASE}/api/v1/results/abc/daily`, expect.any(Object));
  });

  it('appends metric_id when provided', async () => {
    mockOk({});
    await ResultsService.getDailyResults('abc', 'm2');
    const url = mockFetch.mock.calls[0][0] as string;
    expect(url).toContain('metric_id=m2');
  });

  it('throws on non-ok response', async () => {
    mockError(500, 'Server Error');
    await expect(ResultsService.getDailyResults('abc')).rejects.toThrow('Something went wrong on the server (HTTP 500).');
  });
});

describe('ResultsService.getSampleSize', () => {
  it('calls the correct URL', async () => {
    mockOk({ is_adequate: true });
    await ResultsService.getSampleSize('abc');
    expect(mockFetch).toHaveBeenCalledWith(
      `${BASE}/api/v1/results/abc/sample-size`,
      expect.any(Object),
    );
  });

  // The API reads `power_target`; a `power` key was dropped unread (#663).
  it('sends mde and power_target, and no bare power key', async () => {
    mockOk({});
    await ResultsService.getSampleSize('abc', { mde: 0.05, power_target: 0.9 });
    const params = new URL(mockFetch.mock.calls[0][0] as string, 'http://x').searchParams;
    expect(params.get('mde')).toBe('0.05');
    expect(params.get('power_target')).toBe('0.9');
    expect(params.has('power')).toBe(false);
  });

  // #666: with no overrides the server decides every input, so the URL
  // carries no query at all -- above all no fixed baseline.
  it('sends no parameters when the user has changed nothing', async () => {
    mockOk({});
    await ResultsService.getSampleSize('abc');
    expect(mockFetch.mock.calls[0][0]).toBe(`${BASE}/api/v1/results/abc/sample-size`);
  });

  it('sends exactly the overrides it is given', async () => {
    mockOk({});
    await ResultsService.getSampleSize('abc', {
      baseline_conversion_rate: 0.0234,
      confidence_level: 0.9,
      correction_method: 'bonferroni',
    });
    const params = new URL(mockFetch.mock.calls[0][0] as string, 'http://x').searchParams;
    expect(Object.fromEntries(params)).toEqual({
      baseline_conversion_rate: '0.0234',
      confidence_level: '0.9',
      correction_method: 'bonferroni',
    });
  });
});

describe('ResultsService.getSequentialResults', () => {
  it('calls the correct URL', async () => {
    mockOk({ experiment_id: 'abc' });
    await ResultsService.getSequentialResults('abc');
    expect(mockFetch).toHaveBeenCalledWith(
      `${BASE}/api/v1/results/abc/sequential`,
      expect.any(Object),
    );
  });
});

describe('ResultsService.invalidateCache', () => {
  it('calls the correct URL with POST', async () => {
    mockOk({ status: 'ok', experiment_id: 'abc' });
    await ResultsService.invalidateCache('abc');
    expect(mockFetch).toHaveBeenCalledWith(
      `${BASE}/api/v1/results/abc/invalidate-cache`,
      expect.objectContaining({ method: 'POST' }),
    );
  });

  it('returns parsed response', async () => {
    const payload = { status: 'invalidated', experiment_id: 'abc' };
    mockOk(payload);
    const result = await ResultsService.invalidateCache('abc');
    expect(result).toEqual(payload);
  });
});
